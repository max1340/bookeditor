# -*- coding: utf-8 -*-
"""Разбор и точечная правка ``content.opf`` (manifest, spine, metadata)."""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from xml.sax.saxutils import escape

from lxml import etree

from .archive import EpubArchive, safe_xml_parser
from .errors import ERROR, WARNING, ImportIssue, NativeEpubError

HTML_TYPES = ("application/xhtml+xml", "text/html", "application/x-dtbook+xml")
_PLACEHOLDERS = {
    "", "unknown", "unknown author", "anonymous", "n/a", "none", "null", "untitled",
    "неизвестен", "неизвестный", "неизвестно", "неизвестная", "неизвестный автор",
    "автор неизвестен", "автор не указан", "без названия", "без автора",
}


def is_placeholder(value: str) -> bool:
    norm = " ".join(str(value or "").split()).strip().lower()
    if norm in _PLACEHOLDERS:
        return True
    if "," in norm:
        parts = [p.strip() for p in norm.split(",") if p.strip()]
        if not parts or all(p in _PLACEHOLDERS for p in parts):
            return True
    return False


_CREATOR_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)


def pick_creator_name(text: str, file_as: str = "") -> str:
    """Выбирает имя автора из dc:creator и opf:file-as.

    Заглушка («Неизвестный», «Unknown» и т.п.) в одном поле никогда не вытесняет
    настоящее имя в другом. Когда оба поля заполнены, ``file-as`` используется
    только если он задаёт раскладку «Фамилия, Имя» для того же набора слов;
    иначе берётся отображаемый текст ``dc:creator``.
    """
    t = " ".join(str(text or "").split()).strip()
    f = " ".join(str(file_as or "").split()).strip()
    t_ok = bool(t) and not is_placeholder(t)
    f_ok = bool(f) and not is_placeholder(f)
    if t_ok and f_ok:
        if "," in f:
            t_words = sorted(_CREATOR_WORD_RE.findall(t.casefold().replace("ё", "е")))
            f_words = sorted(_CREATOR_WORD_RE.findall(f.casefold().replace("ё", "е")))
            if t_words and t_words == f_words:
                return f
        return t
    if t_ok:
        return t
    if f_ok:
        return f
    return ""


def creator_name(cr: Creator) -> str:
    """Эффективное имя автора из ``Creator`` (с защитой от заглушки в ``file-as``)."""
    return pick_creator_name(cr.text, cr.file_as) if cr.is_author else ""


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
    is_author: bool = True
    can_fill: bool = False


@dataclass
class OpfMetadata:
    title: str = ""
    creators: list[Creator] = field(default_factory=list)
    description: str = ""
    language: str = ""
    identifier: str = ""
    series: str = ""
    series_index: str = ""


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


_DC = "http://purl.org/dc/elements/1.1/"
_OPF = "http://www.idpf.org/2007/opf"


def _metadata(root):
    return next((el for el in root.findall("{*}metadata")
                 if etree.QName(el).namespace in (None, _OPF)), None)


def _dc_fields(md, name):
    return [el for el in md.findall("{*}" + name)
            if etree.QName(el).namespace in (_DC, None, _OPF)]


def _metas(md):
    return [el for el in md.findall("{*}meta") if etree.QName(el).namespace in (None, _OPF)]


def _refinements(md, el):
    ref = el.get("id")
    return [m for m in _metas(md) if ref and m.get("refines") == "#" + ref]


def _creator_refs(md):
    refs = {}
    for ref in _metas(md):
        if ref.get("refines"):
            refs.setdefault(ref.get("refines"), []).append(ref)
    return refs


def _read_creator(el, refs) -> Creator:
    """Учитываем и атрибуты EPUB 2, и связанные по id свойства EPUB 3."""
    roles = [el.get(f"{{{_OPF}}}role"), el.get("role")]
    sort_names = [el.get(f"{{{_OPF}}}file-as"), el.get("file-as")]
    # Не приписываем новому автору чужой идентификатор, вариант имени и т.п.
    can_fill = len(el) == 0
    for ref in refs:
        prop = ref.get("property", "").strip()
        if prop == "role":
            roles.append(_txt(ref))
        elif prop == "file-as":
            sort_names.append(_txt(ref))
        elif prop != "display-seq":
            can_fill = False
    roles = [r.strip() for r in roles if r and r.strip()]
    author_roles = [r.casefold() in ("aut", "author") for r in roles]
    is_author = not roles or any(author_roles)
    names = [" ".join(n.split()) for n in sort_names if n and n.strip()]
    file_as = next((n for n in names if not is_placeholder(n)), names[0] if names else "")
    text = _txt(el)
    return Creator(text, file_as, roles[0] if roles else "", is_author=is_author,
                   can_fill=can_fill and all(author_roles) and is_placeholder(text) and is_placeholder(file_as))


def _all_series_fields(md):
    """Возвращает (calibre_name, calibre_index, coll_name, coll_pos, coll_type) across both schemas."""
    metas = _metas(md)

    def calibre(key):
        fields = [m for m in metas if m.get("name", "").strip().lower() == "calibre:" + key]
        return next((m for m in fields if m.get("content", "").strip()), fields[0] if fields else None)

    cal_name, cal_num = calibre("series"), calibre("series_index")
    refs = {}
    for m in metas:
        if m.get("refines"):
            refs.setdefault(m.get("refines"), {})[m.get("property", "").strip()] = m
    explicit_series = []
    fallback_col = None
    for m in metas:
        if m.get("property", "").strip() != "belongs-to-collection" or m.get("refines") or not _txt(m):
            continue
        extra = refs.get("#" + m.get("id", ""), {})
        kind = extra.get("collection-type")
        if _txt(kind) == "series":
            explicit_series.append((m, extra.get("group-position"), kind))
        elif kind is None and fallback_col is None:
            fallback_col = (m, extra.get("group-position"), None)
    if len(explicit_series) > 1:
        pass
    col_entry = explicit_series[0] if explicit_series else fallback_col
    col_name, col_pos, col_kind = col_entry if col_entry else (None, None, None)
    return cal_name, cal_num, col_name, col_pos, col_kind


def _series_fields(md):
    """Чтение и запись используют одни и те же элементы, включая связь по id."""
    try:
        cal_name, cal_num, col_name, col_pos, _ = _all_series_fields(md)
    except ValueError:
        cal_name = cal_num = col_name = col_pos = None
    if cal_name is not None and cal_name.get("content", "").strip():
        return cal_name, cal_num, False
    if col_name is not None:
        return col_name, col_pos, True
    return cal_name, cal_num, False


def _read_series(md, meta: OpfMetadata) -> None:
    name, number, collection = _series_fields(md)
    if name is None:
        return
    meta.series = _txt(name) if collection else " ".join(name.get("content", "").split())
    if meta.series and number is not None:
        meta.series_index = _txt(number) if collection else number.get("content", "").strip()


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
    md = _metadata(root)
    if md is not None:
        refs = _creator_refs(md)
        for el in md:
            if not isinstance(el.tag, str) or etree.QName(el).namespace not in (_DC, None, _OPF):
                continue
            ln = etree.QName(el).localname.lower()
            if ln == "title" and not meta.title:
                meta.title = _txt(el)
            elif ln == "creator":
                # Пустой dc:creator тоже занимает место: индексы авторов должны совпадать с элементами файла
                meta.creators.append(_read_creator(el, refs.get("#" + el.get("id", ""), ())))
            elif ln == "description" and not meta.description:
                meta.description = _txt(el)
            elif ln == "language" and not meta.language:
                meta.language = _txt(el)
            elif ln == "identifier" and not meta.identifier:
                meta.identifier = _txt(el)
        _read_series(md, meta)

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
    m = re.match(rb'\s*<\?xml[^>]*encoding\s*=\s*["\']([\w.\-]+)["\']', raw)
    enc = m.group(1).decode("ascii") if m else "utf-8"
    if raw.startswith(b"\xef\xbb\xbf"):
        enc = "utf-8-sig"
    try:
        return raw.decode(enc), enc
    except (UnicodeError, LookupError):
        return None


def _fmt_index(value: str) -> str:
    try:
        num = Decimal(str(value or "").strip().replace(",", "."))
    except InvalidOperation:
        return ""
    if not num.is_finite() or abs(num.adjusted()) > 100:
        return ""
    s = format(num, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


# XML проверяет lxml. Лексический проход даёт лишь координаты элементов
# исходного текста, чтобы при записи не сериализовать всё дерево заново.
_TOKEN = re.compile(r"""<!--.*?-->|<!\[CDATA\[.*?\]\]>|<\?.*?\?>|<(?:[^'">]|"[^"]*"|'[^']*')*>""", re.S)
_ATTR = re.compile(r"""([^\s=]+)\s*=\s*("[^"]*"|'[^']*')""")


def _bounds(text, root):
    elements = iter(el for el in root.iter() if isinstance(el.tag, str))
    spans, stack = {}, []
    for token in _TOKEN.finditer(text):
        tag = token.group()
        if tag.startswith(("<!--", "<![CDATA[", "<?")):
            continue
        if tag.startswith("<!"):
            raise ValueError("DTD")
        if tag.startswith("</"):
            if not stack:
                raise ValueError("closing tag")
            el, opening = stack.pop()
            spans[el] = opening, token
        else:
            el = next(elements, None)
            if el is None:
                raise ValueError("opening tag")
            if tag.endswith("/>"):
                spans[el] = token, None
            else:
                stack.append((el, token))
    if stack or next(elements, None) is not None:
        raise ValueError("element count")
    return spans


def _quoted(value):
    return escape(value, {'"': "&quot;", "'": "&apos;"})


class _Patcher:
    def __init__(self, text, root, md):
        self.text = text
        self.md = md
        self.spans = _bounds(text, root)
        self.edits = []
        self.meta_tag = f"{md.prefix}:meta" if md.prefix else "meta"
        ids = [el.get("id") for el in md.iter() if el.get("id")]
        if len(ids) != len(set(ids)):
            raise ValueError("ambiguous metadata id")
        self.ids = {el.get("id") for el in root.iter() if el.get("id")}

    def insert(self, markup):
        _, close = self.spans[self.md]
        if close is None:
            raise ValueError("empty metadata")
        self.edits.append((close.start(), close.start(), markup + "\n  "))

    def remove(self, el, *, with_refs=False):
        if len(el) or (not with_refs and _refinements(self.md, el)):
            raise ValueError("nested metadata")
        opening, close = self.spans[el]
        self.edits.append((opening.start(), (close or opening).end(), ""))

    def attr(self, el, key, value):
        opening, _ = self.spans[el]
        tag = opening.group()
        for match in _ATTR.finditer(tag):
            name = match[1]
            if ":" in name:
                prefix, local = name.split(":", 1)
                name = f"{{{el.nsmap.get(prefix)}}}{local}"
            if name == key:
                if el.get(key) != value:
                    self.edits.append((opening.start() + match.start(2) + 1,
                                       opening.start() + match.end(2) - 1, _quoted(value)))
                return
        pos = opening.end() - (2 if tag.endswith("/>") else 1)
        self.edits.append((pos, pos, f' {key}="{_quoted(value)}"'))

    def content(self, el, value):
        if _txt(el) == value:
            return
        if len(el):
            raise ValueError("mixed content")
        opening, close = self.spans[el]
        if close is None:
            tag = opening.group()[1:-2].split()[0]
            self.edits.append((opening.end() - 2, opening.end(), f">{escape(value)}</{tag}>"))
        else:
            old = self.text[opening.end():close.start()]
            replacement = escape(value)
            if old.startswith("<![CDATA[") and old.endswith("]]>") and "]]>" not in value:
                replacement = "<![CDATA[" + value + "]]>"
            self.edits.append((opening.end(), close.start(), replacement))

    def field(self, key, value, idx=0):
        value = " ".join(str(value or "").split())
        if is_placeholder(value):
            return
        fields = _dc_fields(self.md, key)
        if idx >= len(fields):
            prefix = next((p for p, uri in self.md.nsmap.items() if uri == _DC), None)
            tag = f"{prefix}:{key}" if prefix else key
            ns = "" if prefix or self.md.nsmap.get(None) == _DC else f' xmlns="{_DC}"'
            self.insert(f"<{tag}{ns}>{escape(value)}</{tag}>")
            return
        el = fields[idx] if key == "creator" else next((f for f in fields if _txt(f)), fields[0])
        self.content(el, value)
        if key == "creator":
            parts = value.rsplit(" ", 1)
            file_as = ", ".join(reversed(parts))
            for attr in ("file-as", f"{{{_OPF}}}file-as"):
                if attr in el.attrib:
                    self.attr(el, attr, file_as)
            for ref in _refinements(self.md, el):
                if ref.get("property", "").strip() == "file-as":
                    self.content(ref, file_as)

    def series(self, series):
        name = " ".join(str(series[0] or "").split())
        raw = str(series[1] or "").strip() if len(series) > 1 else ""
        index = _fmt_index(raw)
        cal_name, cal_num, col_name, col_pos, _ = _all_series_fields(self.md)
        if tuple(series) == ("", ""):
            if col_name is not None:
                for ref in _refinements(self.md, col_name):
                    if ref.get("property") not in ("collection-type", "group-position"):
                        raise ValueError("dependent metadata")
                    self.remove(ref)
                self.remove(col_name, with_refs=True)
            if cal_name is not None:
                self.remove(cal_name)
            if cal_num is not None:
                self.remove(cal_num)
            return
        if is_placeholder(name) or (raw and not index):
            return
        tag = self.meta_tag
        has_cal = cal_name is not None or cal_num is not None
        has_col = col_name is not None
        if has_col:
            self.content(col_name, name)
            if not index:
                if col_pos is not None:
                    self.remove(col_pos)
            else:
                old_c = _txt(col_pos) if col_pos is not None else ""
                if _fmt_index(old_c) != index:
                    if col_pos is not None:
                        self.content(col_pos, index)
                    else:
                        ref = col_name.get("id")
                        if not ref:
                            ref = next(f"series{i}" for i in range(len(self.ids) + 1) if f"series{i}" not in self.ids)
                            self.attr(col_name, "id", ref)
                        self.insert(f'<{tag} refines="#{_quoted(ref)}" property="group-position">{index}</{tag}>')
        if has_cal or not has_col:
            if cal_name is not None:
                self.attr(cal_name, "content", name)
            else:
                self.insert(f'<{tag} name="calibre:series" content="{_quoted(name)}"/>')
            if not index:
                if cal_num is not None:
                    self.remove(cal_num)
            else:
                old_k = cal_num.get("content") if cal_num is not None else ""
                if _fmt_index(old_k) != index:
                    value = index if "." in index else index + ".0"
                    if cal_num is None:
                        self.insert(f'<{tag} name="calibre:series_index" content="{value}"/>')
                    else:
                        self.attr(cal_num, "content", value)

    def render(self):
        chunks, pos = [], 0
        for start, end, value in sorted(self.edits, key=lambda edit: edit[:2]):
            if start < pos:
                raise ValueError("overlapping metadata")
            chunks.extend((self.text[pos:start], value))
            pos = end
        chunks.append(self.text[pos:])
        return "".join(chunks)


def _author_before_unknown(text, root):
    """В старом результате Unknown мог остаться перед автором с собственным id.

    Переносим сам элемент автора целиком. Ссылки по id и чужие роли остаются в силе.
    """
    md = _metadata(root)
    fields = _dc_fields(md, "creator")
    if len(fields) < 2 or not _txt(fields[0]) or not is_placeholder(_txt(fields[0])):
        return text
    refs = _creator_refs(md)
    for el in fields:
        cr = _read_creator(el, refs.get("#" + el.get("id", ""), ()))
        if not creator_name(cr):
            continue
        if el is fields[0]:
            return text  # Настоящее имя в file-as.
        spans = _bounds(text, root)
        pos = spans[fields[0]][0].start()
        opening, close = spans[el]
        start, end = opening.start(), (close or opening).end()
        return text[:pos] + text[start:end] + text[pos:start] + text[end:]
    return text


def patch_opf_metadata(
    opf_bytes: bytes, changes: dict[str, str | tuple[str, str]], *, creators: list[str] | None = None
) -> tuple[bytes, list[str]]:
    """Точечная запись OPF. Только явная пара пустых строк удаляет серию."""
    dec = _decode(opf_bytes)
    if dec is None:
        return opf_bytes, []
    text, enc = dec
    try:
        root = etree.fromstring(opf_bytes, safe_xml_parser())
        md = _metadata(root)
        if md is None or text.encode(enc) != opf_bytes:
            return opf_bytes, []
        patch = _Patcher(text, root, md)
        written = []
        for key in ("title", "description", "series"):
            before = len(patch.edits)
            if key == "series":
                if isinstance(changes.get(key), (tuple, list)) and changes[key]:
                    patch.series(changes[key])
            elif key in changes:
                patch.field(key, changes[key])
            if len(patch.edits) > before:
                written.append(key)
        for i, name in enumerate(creators or []):
            before = len(patch.edits)
            patch.field("creator", name, i)
            if len(patch.edits) > before:
                written.append("author" if i == 0 else f"author{i + 1}")
        if written:
            rendered = patch.render()
            out = rendered.encode(enc)
            root = etree.fromstring(out, safe_xml_parser())
            if any(key.startswith("author") for key in written):
                ordered = _author_before_unknown(rendered, root)
                if ordered != rendered:
                    out = ordered.encode(enc)
                    etree.fromstring(out, safe_xml_parser())
            return out, written
    except (ValueError, etree.XMLSyntaxError):
        pass
    return opf_bytes, []
