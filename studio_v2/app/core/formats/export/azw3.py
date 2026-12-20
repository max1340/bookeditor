# -*- coding: utf-8 -*-
"""Запись AZW3 (Kindle Format 8) из ``EbookPackage`` и самопроверка результата.

Строится из той же модели книги, что и EPUB (``fb2_to_package``). Устройство файла
сверено со спецификацией MOBI/KF8 (MobileRead Wiki), с разбором KindleUnpack и с дампом
``calibre-debug --inspect-mobi`` книг, собранных Calibre (Calibre — только проверочный
инструмент разработчика, его код в проект не входит и в работе не используется):

* контейнер PalmDB ``BOOKMOBI``; запись 0 — заголовок PalmDOC (16 байт) + заголовок MOBI
  версии 8 (264 байта) + EXTH + полное название + 8192 нулевых байта;
* текст — «потоки» (FDST): поток 0 — все XHTML-файлы книги, поток 1 — CSS; режется на
  записи по 4096 байт, каждая сжата PalmDOC и дополнена хвостом «многобайтового символа»
  (флаг 1 в extra data flags; последовательности TBS не пишутся);
* каждый XHTML-файл хранится как «скелет» (документ без содержимого) и «фрагменты»
  (куски тела до 8 КБ), которые читалка вставляет в скелет по смещениям; индексы
  SKEL (файлы), FRAG (фрагменты), NCX (оглавление), GUIDE (начало чтения, содержание);
* ссылки внутри книги — ``kindle:pos:fid:XXXX:off:YYYYYYYYYY`` (номер фрагмента и смещение
  в base32), картинки — ``kindle:embed:XXXX``, стили — ``kindle:flow:0001``;
* далее записи картинок (обложка, миниатюра для библиотеки Kindle), FDST, FLIS, FCIS, EOF.

Модуль чистый (lxml + Pillow, если есть); проверка на устройстве Kindle не автоматизирована.
"""

from __future__ import annotations

import logging
import bisect
import hashlib
import io
import posixpath
import re
import struct
from calendar import timegm
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote
from xml.sax.saxutils import escape, quoteattr

from lxml import etree

from ... import diskspace
from .._staging import discard_part, new_part, replace_with_retry
from ..base import ValidationResult
from . import palmdoc
from .fb2_to_xhtml import fb2_to_package
from .kf8_index import CNCX, NULL_INDEX, TagDef, align4, build_index, parse_index
from .package import EPUB_NS, XHTML_NS, Chapter, EbookPackage, ExportResult, TocEntry, relative_href

_log = logging.getLogger(__name__)

RECORD_SIZE = 4096            # байт несжатого текста в одной текстовой записи
CHUNK_SIZE = 8192             # желаемый размер фрагмента (как у Calibre и kindlegen)
COMPRESS = True               # сжатие PalmDOC текстовых записей

MAX_IMAGE_BYTES = 4 * 1024 * 1024   # крупнее — уменьшаем
MAX_IMAGE_SIDE = 3000               # длинная сторона больше — уменьшаем до FIT_SIDE
FIT_SIDE = 2560
THUMB_SIZE = (180, 240)             # миниатюра обложки для библиотеки Kindle

CREATOR_NAME = "FB2 Repair Studio"

_B32 = "0123456789ABCDEFGHIJKLMNOPQRSTUV"
_XML_NS = "http://www.w3.org/XML/1998/namespace"

# Теги, которые получают атрибут aid (как в KF8 от kindlegen/Calibre).
_AID_ABLE = frozenset({
    "a", "abbr", "address", "article", "aside", "audio", "b", "bdo", "blockquote", "body",
    "button", "cite", "code", "dd", "del", "details", "dfn", "div", "dl", "dt", "em",
    "fieldset", "figcaption", "figure", "footer", "h1", "h2", "h3", "h4", "h5", "h6",
    "header", "hgroup", "i", "ins", "kbd", "label", "legend", "li", "map", "mark", "meter",
    "nav", "ol", "output", "p", "pre", "progress", "q", "rp", "rt", "samp", "section",
    "select", "small", "span", "strong", "sub", "summary", "sup", "textarea", "time", "ul",
    "var", "video",
})
_VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
                   "param", "source", "track", "wbr"})
# Чего Kindle не понимает или что не должно попадать в книгу.
_DROP_TAGS = frozenset({"script", "style", "noscript", "object", "embed", "iframe", "form", "input",
                        "button", "select", "textarea", "video", "audio", "canvas", "svg", "math",
                        "template", "link", "meta"})
# HTML5-разделы — в обычные блоки: старые прошивки Kindle знают их хуже, чем div.
_RENAME = {"section": "div", "aside": "div", "article": "div", "nav": "div", "header": "div",
           "footer": "div", "figure": "div", "figcaption": "div", "main": "div"}
# Блоки, внутрь которых можно «спуститься» при нарезке фрагментов.
_CONTAINERS = frozenset({"body", "div", "blockquote"})

_LINK_PH = "kindle:pos:fid:ZZZZ:off:"
_LINK_PH_RE = re.compile(rb"kindle:pos:fid:ZZZZ:off:(\d{10})")
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")
_CTRL_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")

_TOC_LABEL = {"ru": "Содержание", "en": "Contents"}
_START_LABEL = {"ru": "Начало", "en": "Start"}

# Коды языка MOBI (первичные идентификаторы языка Windows LCID).
_LANG_CODES = {
    "ar": 1, "bg": 2, "ca": 3, "zh": 4, "cs": 5, "da": 6, "de": 7, "el": 8, "en": 9, "es": 10,
    "fi": 11, "fr": 12, "he": 13, "hu": 14, "is": 15, "it": 16, "ja": 17, "ko": 18, "nl": 19,
    "no": 20, "nb": 20, "nn": 20, "pl": 21, "pt": 22, "rm": 23, "ro": 24, "ru": 25, "hr": 26,
    "sr": 26, "sk": 27, "sq": 28, "sv": 29, "th": 30, "tr": 31, "ur": 32, "id": 33, "uk": 34,
    "be": 35, "sl": 36, "et": 37, "lv": 38, "lt": 39, "fa": 41, "vi": 42, "hy": 43, "az": 44,
    "eu": 45, "mk": 47, "af": 54, "ka": 55, "hi": 57, "kk": 63, "ky": 64, "uz": 67, "tt": 68,
    "mn": 80, "cy": 82, "gl": 86,
}

_TRANSLIT = dict(zip(
    "абвгдеёжзийклмнопрстуфхцчшщъыьэюяАБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ",
    ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "i", "k", "l", "m", "n", "o", "p", "r",
     "s", "t", "u", "f", "kh", "ts", "ch", "sh", "shch", "", "y", "", "e", "iu", "ia"] * 2,
))

# Служебные записи постоянного вида (спецификация MOBI, MobileRead Wiki).
_FLIS = bytes.fromhex(
    "464c4953000000080041000000000000ffffffff000100030000000300000001ffffffff"
)
_EOF = b"\xe9\x8e\r\n"

_FRAG_TAGS = (
    TagDef("selector", 2, 1, 0x01),
    TagDef("file_number", 3, 1, 0x02),
    TagDef("sequence_number", 4, 1, 0x04),
    TagDef("geometry", 6, 2, 0x08),
)
_SKEL_TAGS = (
    TagDef("chunk_count", 1, 1, 0x03),
    TagDef("geometry", 6, 2, 0x0C),
)
_NCX_TAGS = (
    TagDef("offset", 1, 1, 0x01),
    TagDef("length", 2, 1, 0x02),
    TagDef("label", 3, 1, 0x04),
    TagDef("depth", 4, 1, 0x08),
    TagDef("parent", 21, 1, 0x10),
    TagDef("first_child", 22, 1, 0x20),
    TagDef("last_child", 23, 1, 0x40),
    TagDef("pos_fid", 6, 2, 0x80),
)
_GUIDE_TAGS = (
    TagDef("title", 1, 1, 0x01),
    TagDef("pos_fid", 6, 2, 0x02),
)

_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True,
                          remove_comments=True, remove_pis=True)
_STRICT = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)


def to_base32(value: int, width: int) -> str:
    """Число в base32 KF8 (цифры 0–9, A–V) с ведущими нулями до ``width``."""
    out = ""
    while True:
        value, r = divmod(value, 32)
        out = _B32[r] + out
        if not value:
            break
    return out.rjust(width, "0")


def _esc_text(s: str) -> str:
    return escape(_CTRL_RE.sub("", s))


def _esc_attr(s: str) -> str:
    return escape(_CTRL_RE.sub("", s), {'"': "&quot;"})


# ---------------------------------------------------------------------------
# Картинки
# ---------------------------------------------------------------------------


@dataclass
class _Res:
    data: bytes
    media: str
    is_cover: bool = False


def _fit_image(data: bytes, media: str, *, cover: bool) -> tuple[bytes, str] | None:
    """Картинка для Kindle: JPEG/PNG/GIF, крупные уменьшаем, обложку — в JPEG."""
    if media not in ("image/jpeg", "image/png", "image/gif"):
        return None
    try:
        from PIL import Image
    except Exception:  # без Pillow оставляем как есть (форматы уже проверены images.py)
        return data, media
    try:
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
            too_big = len(data) > MAX_IMAGE_BYTES or max(w, h) > MAX_IMAGE_SIDE
            if getattr(im, "is_animated", False) and not too_big:
                return data, media
            if not too_big and not (cover and media != "image/jpeg"):
                return data, media
            im.load()
            img = im
            if too_big and max(w, h) > FIT_SIDE:
                k = FIT_SIDE / max(w, h)
                img = im.resize((max(1, round(w * k)), max(1, round(h * k))), Image.LANCZOS)
            has_alpha = img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info
            if media == "image/png" and has_alpha and not cover:
                buf = io.BytesIO()
                img.save(buf, format="PNG", optimize=True)
                return buf.getvalue(), "image/png"
            rgb = _to_rgb(img)
            for quality in (88, 80, 70, 60):
                buf = io.BytesIO()
                rgb.save(buf, format="JPEG", quality=quality, optimize=True)
                if buf.tell() <= MAX_IMAGE_BYTES:
                    break
            return buf.getvalue(), "image/jpeg"
    except Exception:
        return data, media


def _to_rgb(img):
    from PIL import Image

    if img.mode in ("RGBA", "LA", "PA", "P"):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    return img.convert("RGB") if img.mode != "RGB" else img


def _thumbnail(data: bytes) -> bytes | None:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            im.load()
            rgb = _to_rgb(im).copy()
        rgb.thumbnail(THUMB_SIZE)
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=80, optimize=True)
        return buf.getvalue()
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Подготовка XHTML для Kindle
# ---------------------------------------------------------------------------

_KINDLE_CSS_EXTRA = """\
.toc p { text-indent: 0; text-align: left; margin: 0.3em 0; }
.toc-l2 { margin-left: 1.5em; }
.toc-l3 { margin-left: 3em; }
.toc-l4 { margin-left: 4.5em; }
"""


def kindle_css(css: str) -> str:
    """CSS для Kindle: без комментариев, @import, @font-face и правил с внешними url()."""
    css = re.sub(r"/\*.*?\*/", "", css or "", flags=re.S)
    css = re.sub(r"@import[^;]*;", "", css)
    css = re.sub(r"@font-face\s*\{[^}]*\}", "", css)
    css = re.sub(r"[^{}]*\{[^}]*url\([^}]*\}", "", css)
    css = css.replace("aside.note", "div.note")   # разделы <aside> пишем как <div>
    return css.strip() + "\n" + _KINDLE_CSS_EXTRA


def _resolve_href(base_file: str, rel: str) -> str:
    rel = unquote(rel)
    if not rel:
        return base_file
    return posixpath.normpath(posixpath.join(posixpath.dirname(base_file), rel))


def _parse_body(ch: Chapter) -> etree._Element:
    src = f'<body xmlns="{XHTML_NS}" xmlns:epub="{EPUB_NS}">{ch.body_html}</body>'
    return etree.fromstring(src.encode("utf-8"), _PARSER)


def _local(el) -> str:
    return etree.QName(el).localname


def _drop(el) -> None:
    """Удаляет элемент, сохраняя текст после него."""
    parent = el.getparent()
    if parent is None:
        return
    tail = el.tail
    if tail:
        prev = el.getprevious()
        if prev is not None:
            prev.tail = (prev.tail or "") + tail
        else:
            parent.text = (parent.text or "") + tail
    parent.remove(el)


def _toc_chapter(pkg: EbookPackage, kept: set[str]) -> Chapter | None:
    """Страница «Содержание» в конце книги (как у Calibre) — для старых прошивок Kindle."""
    href = "text/toc.xhtml"
    label = _TOC_LABEL["ru" if pkg.lang.lower().startswith("ru") else "en"]
    lines: list[str] = []

    def walk(entries: list[TocEntry], depth: int) -> None:
        for e in entries:
            target, _, frag = e.href.partition("#")
            if target in kept:
                rel = relative_href(href, target) + (f"#{frag}" if frag else "")
                lines.append(
                    f'<p class="toc-l{min(depth, 4)}"><a href={quoteattr(rel)}>{_esc_text(e.title)}</a></p>'
                )
            walk(e.children, depth + 1)

    walk(pkg.toc, 1)
    if len(lines) < 2:
        return None
    body = f'<div class="toc">\n<h1 class="title">{_esc_text(label)}</h1>\n' + "\n".join(lines) + "\n</div>"
    return Chapter("toc", href, label, body, "toc")


# ---------------------------------------------------------------------------
# Сборка KF8
# ---------------------------------------------------------------------------


@dataclass
class _Doc:
    chapter: Chapter
    body: etree._Element
    data: bytes = b""
    ids: dict[str, int] = field(default_factory=dict)
    body_pos: int = 0
    chunks: list[tuple[int, int, str]] = field(default_factory=list)   # (начало, конец, селектор)


@dataclass
class Kf8Book:
    """Собранный AZW3 и сведения для проверки (тесты сравнивают с разбором файла)."""

    data: bytes
    documents: list[bytes]          # полные XHTML-файлы (скелет + фрагменты), как их соберёт читалка
    hrefs: list[str]
    kinds: list[str]
    css: bytes
    resources: list[bytes]
    cover_index: int | None
    thumb_index: int | None
    warnings: list[str]


class _Serializer:
    """XHTML без пространств имён с точными байтовыми смещениями каждого элемента."""

    def __init__(self, prefix: bytes):
        self.buf = bytearray(prefix)
        self.spans: dict[etree._Element, tuple[int, int]] = {}   # (начало, конец вместе с хвостом)
        self.ids: dict[str, int] = {}

    def w(self, s: str) -> None:
        self.buf += s.encode("utf-8")

    def element(self, el) -> None:
        start = len(self.buf)
        tag = el.tag
        attrs = "".join(f' {k}="{_esc_attr(v)}"' for k, v in el.attrib.items())
        eid = el.get("id")
        if eid and eid not in self.ids:
            self.ids[eid] = start
        if tag in _VOID and len(el) == 0 and not el.text:
            self.w(f"<{tag}{attrs}/>")
        else:
            self.w(f"<{tag}{attrs}>")
            if el.text:
                self.w(_esc_text(el.text))
            for ch in el:
                self.element(ch)
            self.w(f"</{tag}>")
        if el.tail:
            self.w(_esc_text(el.tail))
        self.spans[el] = (start, len(self.buf))


def _is_container(el) -> bool:
    if el.tag not in _CONTAINERS or len(el) == 0 or not el.get("aid"):
        return False
    if (el.text or "").strip():
        return False
    return all(not (ch.tail or "").strip() for ch in el)


def _chunk(body, spans: dict) -> list[tuple[int, int, str]]:
    """Нарезка тела на фрагменты до CHUNK_SIZE по границам элементов.

    Большой блок-контейнер (div/blockquote без собственного текста) остаётся в скелете
    своими тегами, а нарезаются его дети. Селектор ``P-`` — фрагмент внутри родителя с этим
    aid, ``S-`` — после «разрезанного» соседа с этим aid (как в KF8 от kindlegen).
    """
    chunks: list[tuple[int, int, str]] = []

    def process(container) -> None:
        sel = f"P-//*[@aid='{container.get('aid')}']"
        cur: list | None = None
        for child in container:
            start, end = spans[child]
            if end - start > CHUNK_SIZE and _is_container(child):
                if cur is not None:
                    chunks.append(tuple(cur))
                    cur = None
                process(child)
                sel = f"S-//*[@aid='{child.get('aid')}']"
                continue
            if cur is not None and end - cur[0] > CHUNK_SIZE:
                chunks.append(tuple(cur))
                cur = None
            if cur is None:
                cur = [start, end, sel]
            else:
                cur[1] = end
        if cur is not None:
            chunks.append(tuple(cur))

    process(body)
    return chunks


def _date_iso(date: str) -> str:
    parts = (date or "").split("-")
    if not parts or not parts[0].isdigit():
        return ""
    y = parts[0]
    m = parts[1] if len(parts) > 1 else "01"
    d = parts[2] if len(parts) > 2 else "01"
    return f"{y}-{m}-{d}T00:00:00+00:00"


def _timestamp(modified: str) -> int:
    try:
        dt = datetime.strptime(modified, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        return timegm(dt.utctimetuple())
    except Exception:
        return 0


def _mobi_lang(lang: str) -> int:
    return _LANG_CODES.get((lang or "").split("-")[0].lower(), 0)


def _palm_name(title: str) -> bytes:
    s = "".join(_TRANSLIT.get(c, c) for c in title)
    s = re.sub(r"[^A-Za-z0-9&\-.]", "_", s)[:31]
    return (s or "book").encode("ascii")


def _exth(items: list[tuple[int, bytes | int]]) -> bytes:
    body = bytearray()
    for code, val in items:
        data = struct.pack(">L", val) if isinstance(val, int) else bytes(val)
        body += struct.pack(">LL", code, len(data) + 8) + data
    raw = b"EXTH" + struct.pack(">LL", 12 + len(body), len(items)) + bytes(body)
    return raw + b"\0" * ((-len(raw)) % 4)


def _fcis(text_length: int) -> bytes:
    return (b"FCIS\x00\x00\x00\x14\x00\x00\x00\x10\x00\x00\x00\x02\x00\x00\x00\x00"
            + struct.pack(">L", text_length)
            + b"\x00\x00\x00\x00\x00\x00\x00\x28\x00\x00\x00\x00\x00\x00\x00\x28"
              b"\x00\x00\x00\x08\x00\x01\x00\x01\x00\x00\x00\x00")


def _text_records(text: bytes) -> list[bytes]:
    """Текстовые записи по 4096 байт; хвост — недостающие байты UTF-8 символа + их число."""
    out: list[bytes] = []
    n = len(text)
    pos = 0
    while pos < n:
        end = min(pos + RECORD_SIZE, n)
        chunk = text[pos:end]
        j = end
        while j < n and j - end < 3 and (text[j] & 0xC0) == 0x80:
            j += 1
        overlap = text[end:j]
        data = palmdoc.compress(chunk) if COMPRESS else chunk
        out.append(data + overlap + bytes((len(overlap),)))
        pos = end
    return out


def build_kf8(pkg: EbookPackage) -> Kf8Book:
    """Собирает AZW3 в памяти."""
    warnings = list(pkg.warnings)

    # -- картинки ------------------------------------------------------------
    resources: list[_Res] = []
    res_by_href: dict[str, int] = {}
    for r in pkg.resources:
        fit = _fit_image(r.data, r.media_type, cover=r.is_cover)
        if fit is None:
            warnings.append("Картинка в неподдерживаемом Kindle формате пропущена")
            continue
        res_by_href[r.href] = len(resources)
        resources.append(_Res(fit[0], fit[1], r.is_cover))
    cover_index = next((i for i, r in enumerate(resources) if r.is_cover), None)
    thumb_index = None
    if cover_index is not None:
        thumb = _thumbnail(resources[cover_index].data)
        if thumb:
            thumb_index = len(resources)
            resources.append(_Res(thumb, "image/jpeg"))

    # -- главы: обложку показывает сам Kindle (EXTH), отдельная страница не нужна ----------
    chapters = [c for c in pkg.chapters if c.kind != "cover"]
    if not chapters:
        raise ValueError("В книге нет текста для AZW3")
    toc_ch = _toc_chapter(pkg, {c.href for c in chapters})
    if toc_ch is not None:
        chapters.append(toc_ch)
    docs = [_Doc(c, _parse_body(c)) for c in chapters]
    ids_by_href: dict[str, set[str]] = {}
    for d in docs:
        ids_by_href[d.chapter.href] = {
            el.get("id") for el in d.body.iter() if isinstance(el.tag, str) and el.get("id")
        }

    links: list[tuple[str, str]] = []
    dropped_links = 0

    def link_key(base: str, raw: str) -> tuple[str, str] | None:
        target, _, frag = raw.partition("#")
        file_ = _resolve_href(base, target) if target else base
        frag = unquote(frag)
        if file_ not in ids_by_href:
            return None
        if frag and frag not in ids_by_href[file_]:
            return None
        return file_, frag

    aid_counter = 0
    for d in docs:
        base = d.chapter.href
        body = d.body
        doomed = [el for el in body.iter() if isinstance(el.tag, str) and _local(el) in _DROP_TAGS]
        for el in doomed:
            if not any(a in doomed for a in el.iterancestors()):
                _drop(el)
        for el in body.iter():
            name = _local(el)
            el.tag = _RENAME.get(name, name)
            new_attrs: list[tuple[str, str]] = []
            for k, v in el.attrib.items():
                if k.startswith("{"):
                    ns, local = k[1:].split("}", 1)
                    if ns == EPUB_NS and local == "type" and el.tag == "a":
                        new_attrs.append(("type", v))
                    continue
                if k.lower().startswith("on") or k == "aid":
                    continue
                new_attrs.append((k, v))
            el.attrib.clear()
            for k, v in new_attrs:
                el.set(k, v)
            if el.tag == "img":
                src = el.get("src") or ""
                idx = None if _SCHEME_RE.match(src) else res_by_href.get(_resolve_href(base, src))
                if idx is None:
                    el.set("src", "")   # пометка: удалить ниже
                else:
                    el.set("src", f"kindle:embed:{to_base32(idx + 1, 4)}?mime={resources[idx].media}")
            elif el.tag == "a" and el.get("href") is not None:
                href = el.get("href") or ""
                if _SCHEME_RE.match(href):
                    continue
                key = link_key(base, href)
                if key is None:
                    del el.attrib["href"]
                    dropped_links += 1
                else:
                    el.set("href", f"{_LINK_PH}{len(links):010d}")
                    links.append(key)
        for el in [e for e in body.iter("img") if not e.get("src")]:
            _drop(el)
        etree.cleanup_namespaces(body)
        if len(body) == 0:
            etree.SubElement(body, "div")
        if not (body.text or "").strip():
            body.text = "\n"
        if not (body[-1].tail or "").strip():
            body[-1].tail = "\n"

        def assign(el, in_table: bool) -> None:
            nonlocal aid_counter
            if el.tag == "table":
                in_table = True
            if not in_table and el.tag in _AID_ABLE:
                el.set("aid", to_base32(aid_counter, 1))
                aid_counter += 1
            for ch in el:
                assign(ch, in_table)

        assign(body, False)
    if dropped_links:
        warnings.append(f"Ссылок, которые некуда вести в AZW3: {dropped_links} — оставлен только текст")

    # -- сериализация и фрагменты ------------------------------------------------
    lang = pkg.lang or "ru"
    for d in docs:
        title = d.chapter.title or pkg.title or ""
        prefix = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<html xmlns="{XHTML_NS}" lang={quoteattr(lang)} xml:lang={quoteattr(lang)}>\n'
            "<head>\n"
            f"<title>{_esc_text(title)}</title>\n"
            '<meta http-equiv="Content-Type" content="text/html; charset=utf-8"/>\n'
            '<link rel="stylesheet" type="text/css" href="kindle:flow:0001?mime=text/css"/>\n'
            "</head>\n"
        ).encode("utf-8")
        ser = _Serializer(prefix)
        ser.element(d.body)
        ser.w("\n</html>\n")
        d.data = bytes(ser.buf)
        d.ids = ser.ids
        d.body_pos = ser.spans[d.body][0]
        d.chunks = _chunk(d.body, ser.spans)

    file_starts: list[int] = []
    pos = 0
    for d in docs:
        file_starts.append(pos)
        pos += len(d.data)
    flow0_len = pos
    doc_index = {d.chapter.href: i for i, d in enumerate(docs)}

    chunk_table: list[tuple[int, str, int, int, int, int]] = []   # insert, селектор, файл, номер, начало, длина
    for fi, d in enumerate(docs):
        cp = 0
        for s, e, sel in d.chunks:
            chunk_table.append((file_starts[fi] + s, sel, fi, len(chunk_table), cp, e - s))
            cp += e - s
    chunk_starts = [c[0] for c in chunk_table]

    def abs_pos(key: tuple[str, str]) -> int:
        fi = doc_index[key[0]]
        d = docs[fi]
        return file_starts[fi] + (d.ids.get(key[1], d.body_pos) if key[1] else d.body_pos)

    def pos_fid(p: int) -> tuple[int, int]:
        k = bisect.bisect_right(chunk_starts, p) - 1
        if k >= 0 and p < chunk_table[k][0] + chunk_table[k][5]:
            return k, p - chunk_table[k][0]
        if k + 1 < len(chunk_table):
            return k + 1, 0    # место в скелете: ссылаемся на начало следующего фрагмента
        return k, p - chunk_table[k][0]

    def link_value(key: tuple[str, str]) -> bytes:
        fid, off = pos_fid(abs_pos(key))
        return f"kindle:pos:fid:{to_base32(fid, 4)}:off:{to_base32(off, 10)}".encode("ascii")

    documents: list[bytes] = []
    flow0 = bytearray()
    for d in docs:
        data = _LINK_PH_RE.sub(lambda m: link_value(links[int(m.group(1))]), d.data)
        if len(data) != len(d.data):
            raise ValueError("Длина ссылок изменилась при подстановке")
        d.data = data
        documents.append(data)
        skel = bytearray()
        prev = 0
        for s, e, _sel in d.chunks:
            skel += data[prev:s]
            prev = e
        skel += data[prev:]
        flow0 += skel
        for s, e, _sel in d.chunks:
            flow0 += data[s:e]
    assert len(flow0) == flow0_len

    css = kindle_css(pkg.css).encode("utf-8")
    text = bytes(flow0) + css
    flows = [(0, flow0_len), (flow0_len, len(text))]

    # -- индексы -----------------------------------------------------------------
    frag_cncx = CNCX([c[1] for c in chunk_table])
    frag_entries = [
        (f"{c[0]:010d}", {"selector": [frag_cncx.offset(c[1])], "file_number": [c[2]],
                          "sequence_number": [c[3]], "geometry": [c[4], c[5]]})
        for c in chunk_table
    ]
    skel_entries = []
    for fi, d in enumerate(docs):
        skel_len = len(d.data) - sum(e - s for s, e, _ in d.chunks)
        n = len(d.chunks)
        skel_entries.append((f"SKEL{fi:010d}", {"chunk_count": [n, n],
                                                 "geometry": [file_starts[fi], skel_len, file_starts[fi], skel_len]}))

    # оглавление: порядок статей — по глубине, внутри глубины — по порядку книги
    flat: list[dict] = []

    def walk(entries: list[TocEntry], depth: int, parent: int | None) -> None:
        for e in entries:
            target, _, frag = e.href.partition("#")
            key = (target, unquote(frag))
            if target not in doc_index or (key[1] and key[1] not in docs[doc_index[target]].ids):
                walk(e.children, depth, parent)
                continue
            idx = len(flat)
            flat.append({"title": e.title or pkg.title, "pos": abs_pos(key), "depth": depth,
                         "parent": parent, "children": []})
            if parent is not None:
                flat[parent]["children"].append(idx)
            walk(e.children, depth + 1, idx)

    walk(pkg.toc, 0, None)
    ncx_entries = []
    ncx_cncx = None
    if flat:
        order = sorted(range(len(flat)), key=lambda i: (flat[i]["depth"], i))
        new_index = {old: new for new, old in enumerate(order)}
        ncx_cncx = CNCX([flat[i]["title"] for i in order])
        width = max(2, len(f"{len(flat) - 1:X}"))
        for old in order:
            e = flat[old]
            end = flow0_len
            for j in range(old + 1, len(flat)):
                if flat[j]["depth"] <= e["depth"] and flat[j]["pos"] > e["pos"]:
                    end = flat[j]["pos"]
                    break
            fid, off = pos_fid(e["pos"])
            vals: dict[str, list[int]] = {
                "offset": [e["pos"]], "length": [max(0, end - e["pos"])],
                "label": [ncx_cncx.offset(e["title"])], "depth": [e["depth"]],
            }
            if e["parent"] is not None:
                vals["parent"] = [new_index[e["parent"]]]
            if e["children"]:
                kids = [new_index[c] for c in e["children"]]
                vals["first_child"] = [min(kids)]
                vals["last_child"] = [max(kids)]
            vals["pos_fid"] = [fid, off]
            ncx_entries.append((f"{new_index[old]:0{width}X}", vals))

    first_text = next((d for d in docs if d.chapter.kind == "text"), docs[0])
    start_pos = abs_pos((first_text.chapter.href, ""))
    guide_refs = [("text", _START_LABEL["ru" if lang.lower().startswith("ru") else "en"], start_pos)]
    if toc_ch is not None:
        guide_refs.append(("toc", toc_ch.title, abs_pos((toc_ch.href, ""))))
    guide_refs.sort(key=lambda g: g[0])
    guide_cncx = CNCX([g[1] for g in guide_refs])
    guide_entries = [(g[0], {"title": [guide_cncx.offset(g[1])], "pos_fid": list(pos_fid(g[2]))})
                     for g in guide_refs]

    # -- записи ------------------------------------------------------------------
    records: list[bytes] = [b""]
    records.extend(_text_records(text))
    n_text = len(records) - 1
    text_size = sum(len(r) for r in records[1:])
    if text_size % 4:
        records.append(b"\0" * ((-text_size) % 4))   # выравнивание следующих записей
    first_non_text = len(records)
    chunk_index = len(records)
    records.extend(build_index(frag_entries, _FRAG_TAGS, frag_cncx))
    skel_index = len(records)
    records.extend(build_index(skel_entries, _SKEL_TAGS))
    guide_index = len(records)
    records.extend(build_index(guide_entries, _GUIDE_TAGS, guide_cncx))
    ncx_index = NULL_INDEX
    if ncx_entries:
        ncx_index = len(records)
        records.extend(build_index(ncx_entries, _NCX_TAGS, ncx_cncx))
    first_resource = NULL_INDEX
    if resources:
        first_resource = len(records)
        records.extend(r.data for r in resources)
    fdst_index = len(records)
    fdst = b"FDST" + struct.pack(">LL", 12, len(flows)) + b"".join(struct.pack(">LL", s, e) for s, e in flows)
    records.append(fdst)
    flis_index = len(records)
    records.append(_FLIS)
    fcis_index = len(records)
    records.append(_fcis(len(text)))
    records.append(_EOF)

    # -- EXTH и запись 0 ---------------------------------------------------------
    asin = pkg.identifier.rsplit(":", 1)[-1] or hashlib.sha1(pkg.title.encode("utf-8")).hexdigest()
    title_b = (pkg.title or "Без названия").encode("utf-8")
    exth: list[tuple[int, bytes | int]] = []
    for a in pkg.authors:
        if a.display:
            exth.append((100, a.display.encode("utf-8")))
    if pkg.publisher:
        exth.append((101, pkg.publisher.encode("utf-8")))
    if pkg.annotation:
        exth.append((103, pkg.annotation.encode("utf-8")))
    date_iso = _date_iso(pkg.date)
    if date_iso:
        exth.append((106, date_iso.encode("ascii")))
    exth.append((108, CREATOR_NAME.encode("ascii")))
    exth.append((113, asin.encode("ascii", "ignore")))
    exth.append((116, start_pos))
    exth.append((125, len(resources)))
    if cover_index is not None:
        exth.append((129, f"kindle:embed:{to_base32(cover_index + 1, 4)}".encode("ascii")))
    exth.append((131, 0))
    if cover_index is not None:
        exth.append((201, cover_index))
        if thumb_index is not None:
            exth.append((202, thumb_index))
        exth.append((203, 0))
    # Номер версии создающей программы — как у kindlegen 2.9 (так делает и Calibre):
    # по нему прошивки Kindle включают полную поддержку KF8.
    exth.extend([(204, 200), (205, 2), (206, 9), (207, 0)])
    exth.append((501, b"EBOK"))
    exth.append((503, title_b))
    exth.append((524, lang.encode("ascii", "ignore")))
    exth.append((535, b"0730-890adc2"))
    exth_b = _exth(exth)

    mobi = bytearray(264)
    mobi[0:4] = b"MOBI"
    uid = struct.unpack(">L", hashlib.sha1(pkg.identifier.encode("utf-8")).digest()[:4])[0]
    struct.pack_into(">LLLLL", mobi, 4, 264, 2, 65001, uid, 8)
    mobi[24:64] = b"\xff" * 40                                   # индексы orth/infl/extra — нет
    title_off = 16 + 264 + len(exth_b)
    struct.pack_into(">LLLLLLL", mobi, 64, first_non_text, title_off, len(title_b),
                     _mobi_lang(lang), 0, 0, 8)
    struct.pack_into(">L", mobi, 92, first_resource)
    struct.pack_into(">L", mobi, 112, 0x50)                      # EXTH есть
    struct.pack_into(">LL", mobi, 148, NULL_INDEX, NULL_INDEX)   # unknown, DRM offset
    struct.pack_into(">LLLLLL", mobi, 176, fdst_index, len(flows), fcis_index, 1, flis_index, 1)
    struct.pack_into(">LL", mobi, 208, NULL_INDEX, 0)            # SRCS
    mobi[216:224] = b"\xff" * 8
    struct.pack_into(">LLLLL", mobi, 224, 1, ncx_index, chunk_index, skel_index, NULL_INDEX)
    struct.pack_into(">LLLLL", mobi, 244, guide_index, NULL_INDEX, 0, NULL_INDEX, 0)
    palm = struct.pack(">HHLHHHH", 2 if COMPRESS else 1, 0, len(text), n_text, RECORD_SIZE, 0, 0)
    records[0] = palm + bytes(mobi) + exth_b + title_b + b"\0" * 8192

    # -- PalmDB ------------------------------------------------------------------
    n = len(records)
    stamp = _timestamp(pkg.modified)
    head = bytearray()
    head += _palm_name(pkg.title).ljust(32, b"\0")
    head += struct.pack(">HHLLLLLL", 0, 0, stamp, stamp, 0, 0, 0, 0)
    head += b"BOOKMOBI"
    head += struct.pack(">LLH", 2 * n - 1, 0, n)
    offset = len(head) + 8 * n + 2
    for i, rec in enumerate(records):
        head += struct.pack(">LL", offset, 2 * i)
        offset += len(rec)
    head += b"\0\0"
    data = bytes(head) + b"".join(records)

    return Kf8Book(
        data=data,
        documents=documents,
        hrefs=[d.chapter.href for d in docs],
        kinds=[d.chapter.kind for d in docs],
        css=css,
        resources=[r.data for r in resources],
        cover_index=cover_index,
        thumb_index=thumb_index,
        warnings=warnings,
    )


def build_azw3(pkg: EbookPackage, target: Path | str) -> ExportResult:
    """Записывает AZW3 в ``target`` (через временный файл) и возвращает итог без проверки."""
    target = Path(target)
    try:
        book = build_kf8(pkg)
    except Exception as exc:
        _log.warning("Сборка AZW3 не удалась: %s: %s", type(exc).__name__, exc)
        reason = str(exc) if isinstance(exc, ValueError) and "нет текста" in str(exc) else ""
        message = f"Не удалось собрать AZW3: {reason}." if reason else "Не удалось собрать AZW3. Подробности записаны в журнал."
        return ExportResult(False, None, 0, message, warnings=tuple(pkg.warnings))
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = new_part(target)
    try:
        tmp.write_bytes(book.data)
        replace_with_retry(tmp, target, track=False)  # target здесь — .part конвертера, не итоговый файл
    except Exception as exc:
        discard_part(tmp)
        _log.warning("Запись AZW3 не удалась: %s: %s", type(exc).__name__, exc)
        return ExportResult(False, None, 0, "Не удалось записать AZW3. Проверьте свободное место и доступ к папке.",
                            warnings=tuple(book.warnings), error_kind=diskspace.error_kind(exc))
    return ExportResult(True, target, len(book.data), "AZW3 собран", warnings=tuple(book.warnings))


def export_azw3(
    source,
    target: Path | str,
    *,
    fallback_title: str = "",
    modified: str | None = None,
) -> ExportResult:
    """FB2 (корень, текст, байты или путь) → проверенный AZW3 в ``target``.

    Если самопроверка нашла ошибки, файл удаляется и возвращается ``ok=False``
    (рабочий FB2 при этом не затрагивается).
    """
    try:
        pkg = fb2_to_package(source, fallback_title=fallback_title, modified=modified)
    except Exception as exc:
        _log.warning("Подготовка книги для AZW3 не удалась: %s: %s", type(exc).__name__, exc)
        reason = str(exc) if isinstance(exc, ValueError) else ""
        message = f"Не удалось подготовить книгу для AZW3: {reason}." if reason else "Не удалось подготовить книгу для AZW3. Подробности записаны в журнал."
        return ExportResult(False, None, 0, message)
    res = build_azw3(pkg, target)
    if not res.ok:
        return res
    check = validate_azw3(res.path)
    if not check.ok:
        try:
            Path(res.path).unlink()
        except OSError:
            pass
        return ExportResult(
            False, None, 0, "AZW3 не прошёл проверку структуры",
            errors=check.errors, warnings=res.warnings,
        )
    return res


# ---------------------------------------------------------------------------
# Разбор и самопроверка
# ---------------------------------------------------------------------------


@dataclass
class Kf8Read:
    """Разобранный AZW3 (то, что увидит читалка)."""

    records: list[bytes]
    header: dict[str, int]
    exth: dict[int, list[bytes]]
    title: str
    text: bytes
    flows: list[bytes]
    skeletons: list[tuple[str, dict[int, list[int]]]]
    fragments: list[tuple[int, str, int, int, int, int]]   # insert, селектор, файл, номер, начало, длина
    parts: list[bytes]
    part_starts: list[int]
    ncx: list[dict]
    guide: list[dict]
    resources: list[bytes]


def _trailing_size(rec: bytes, flags: int) -> int:
    size = len(rec)
    num = 0
    f = flags >> 1
    while f:
        if f & 1:
            # обратный varint с конца записи
            val = 0
            shift = 0
            p = size - num
            while p > 0:
                b = rec[p - 1]
                val |= (b & 0x7F) << shift
                shift += 7
                p -= 1
                if b & 0x80 or shift >= 28:
                    break
            num += val
        f >>= 1
    if flags & 1:
        num += (rec[size - num - 1] & 0x3) + 1
    return num


def read_azw3(data: bytes) -> Kf8Read:
    """Разбирает AZW3 (только то, что пишет этот модуль: KF8 без DRM и без HUFF/CDIC)."""
    if len(data) < 78 or data[60:68] != b"BOOKMOBI":
        raise ValueError("Это не файл MOBI/AZW3")
    n = struct.unpack_from(">H", data, 76)[0]
    offs = [struct.unpack_from(">L", data, 78 + 8 * i)[0] for i in range(n)]
    if any(b < a for a, b in zip(offs, offs[1:])) or (offs and offs[-1] > len(data)):
        raise ValueError("Таблица записей PalmDB повреждена")
    records = [data[offs[i]:(offs[i + 1] if i + 1 < n else len(data))] for i in range(n)]
    r0 = records[0]
    comp, text_len, n_text, rec_size, enc = struct.unpack_from(">HxxLHHH", r0, 0)
    if r0[16:20] != b"MOBI":
        raise ValueError("Нет заголовка MOBI")
    h = {
        "compression": comp, "text_length": text_len, "text_records": n_text, "record_size": rec_size,
        "encryption": enc,
    }
    (h["header_length"], h["type"], h["encoding"], h["uid"], h["version"]) = struct.unpack_from(">LLLLL", r0, 20)
    (h["first_non_text"], h["title_offset"], h["title_length"], h["language"]) = struct.unpack_from(">LLLL", r0, 80)
    h["min_version"], h["first_resource"] = struct.unpack_from(">LL", r0, 104)
    h["exth_flags"] = struct.unpack_from(">L", r0, 128)[0]
    (h["fdst"], h["fdst_count"], h["fcis"], _, h["flis"], _) = struct.unpack_from(">LLLLLL", r0, 192)
    (h["extra_flags"], h["ncx"], h["chunk"], h["skel"], h["datp"], h["guide"]) = struct.unpack_from(">LLLLLL", r0, 240)
    exth: dict[int, list[bytes]] = {}
    if h["exth_flags"] & 0x40:
        p = 16 + h["header_length"]
        if r0[p:p + 4] != b"EXTH":
            raise ValueError("Нет блока EXTH")
        _ln, cnt = struct.unpack_from(">LL", r0, p + 4)
        q = p + 12
        for _ in range(cnt):
            code, ln = struct.unpack_from(">LL", r0, q)
            exth.setdefault(code, []).append(r0[q + 8:q + ln])
            q += ln
    title = r0[h["title_offset"]:h["title_offset"] + h["title_length"]].decode("utf-8")

    text = bytearray()
    for i in range(1, n_text + 1):
        rec = records[i]
        rec = rec[:len(rec) - _trailing_size(rec, h["extra_flags"])]
        chunk = palmdoc.decompress(rec) if comp == 2 else rec
        if len(chunk) > rec_size:
            raise ValueError(f"Текстовая запись {i} длиннее {rec_size} байт")
        text += chunk
    text = bytes(text)
    if len(text) != text_len:
        raise ValueError("Длина текста не совпадает с заголовком")

    fd = records[h["fdst"]]
    if fd[:4] != b"FDST":
        raise ValueError("Нет записи FDST")
    nsec = struct.unpack_from(">L", fd, 8)[0]
    secs = [struct.unpack_from(">LL", fd, 12 + 8 * k) for k in range(nsec)]
    flows = [text[s:e] for s, e in secs]

    skels, _ = parse_index(records, h["skel"])
    frag_raw, frag_strings = parse_index(records, h["chunk"])
    fragments = [
        (int(label), frag_strings.get(v[2][0], ""), v[3][0], v[4][0], v[6][0], v[6][1])
        for label, v in frag_raw
    ]
    flow0 = flows[0] if flows else b""
    parts: list[bytes] = []
    part_starts: list[int] = []
    fp = 0
    for _label, v in skels:
        count = v[1][0]
        start, length = v[6][0], v[6][1]
        skeleton = flow0[start:start + length]
        base = start + length
        for _ in range(count):
            insert, _sel, _fno, _seq, _sp, flen = fragments[fp]
            local = insert - start
            if not 0 <= local <= len(skeleton):
                raise ValueError("Фрагмент вставляется за пределы скелета")
            head, tail = skeleton[:local], skeleton[local:]
            if head.rfind(b"<") > head.rfind(b">") or (tail.find(b">") != -1 and tail.find(b">") < tail.find(b"<")):
                raise ValueError("Фрагмент вставляется внутрь тега")
            skeleton = head + flow0[base:base + flen] + tail
            base += flen
            fp += 1
        parts.append(skeleton)
        part_starts.append(start)

    ncx: list[dict] = []
    if h["ncx"] != NULL_INDEX:
        raw, strings = parse_index(records, h["ncx"])
        for label, v in raw:
            ncx.append({
                "label": label, "offset": v.get(1, [None])[0], "length": v.get(2, [None])[0],
                "title": strings.get(v.get(3, [-1])[0]), "depth": v.get(4, [0])[0],
                "parent": v.get(21, [None])[0], "first_child": v.get(22, [None])[0],
                "last_child": v.get(23, [None])[0], "pos_fid": tuple(v.get(6, ())),
            })
    guide: list[dict] = []
    if h["guide"] != NULL_INDEX:
        raw, strings = parse_index(records, h["guide"])
        for label, v in raw:
            guide.append({"type": label, "title": strings.get(v.get(1, [-1])[0]), "pos_fid": tuple(v.get(6, ()))})

    resources: list[bytes] = []
    if h["first_resource"] != NULL_INDEX:
        count = struct.unpack(">L", exth[125][0])[0] if 125 in exth else h["fdst"] - h["first_resource"]
        resources = records[h["first_resource"]:h["first_resource"] + count]

    return Kf8Read(records, h, exth, title, text, flows, skels, fragments, parts, part_starts, ncx, guide, resources)


_POS_RE = re.compile(rb"kindle:pos:fid:([0-9A-V]{4}):off:([0-9A-V]{10})")
_EMBED_RE = re.compile(rb"kindle:embed:([0-9A-V]{4})")
_FLOW_RE = re.compile(rb"kindle:flow:([0-9A-V]{4})")


def _is_image(data: bytes) -> bool:
    return data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n" or data[:6] in (b"GIF87a", b"GIF89a")


def validate_azw3(path: Path | str) -> ValidationResult:
    """Структурная проверка AZW3: заголовки, текст, потоки, индексы, файлы, ссылки, обложка."""
    errors: list[str] = []
    try:
        book = read_azw3(Path(path).read_bytes())
    except Exception as exc:
        return ValidationResult(False, (f"Файл не разбирается: {exc}",))
    h = book.header
    if h["version"] != 8 or h["min_version"] != 8:
        errors.append("Версия MOBI не 8 (KF8)")
    if h["compression"] not in (1, 2):
        errors.append("Неизвестное сжатие текста")
    if h["encryption"]:
        errors.append("Файл помечен как зашифрованный")
    if h["encoding"] != 65001:
        errors.append("Кодировка текста не UTF-8")
    if not book.title:
        errors.append("Нет названия книги")
    for code, label in ((503, "название"), (501, "тип документа"), (524, "язык")):
        if code not in book.exth:
            errors.append(f"В EXTH нет поля: {label}")
    if book.exth.get(501, [b""])[0] != b"EBOK":
        errors.append("Тип документа не EBOK")

    total = 0
    if not book.flows or sum(len(f) for f in book.flows) != len(book.text):
        errors.append("Потоки FDST не покрывают текст целиком")
    flow0 = book.flows[0] if book.flows else b""
    nflows = len(book.flows)
    if h["fdst_count"] != nflows:
        errors.append("Число потоков в заголовке не совпадает с FDST")
    if len(book.parts) != len(book.skeletons):
        errors.append("Число файлов не совпадает с индексом SKEL")
    total = sum(v[6][1] for _l, v in book.skeletons) + sum(f[5] for f in book.fragments)
    if total != len(flow0):
        errors.append("Скелеты и фрагменты не покрывают поток текста")
    if sum(v[1][0] for _l, v in book.skeletons) != len(book.fragments):
        errors.append("Число фрагментов не совпадает с индексом FRAG")

    nfrag = len(book.fragments)
    nres = len(book.resources)

    def check_pos(fid: int, off: int, where: str) -> None:
        if not 0 <= fid < nfrag:
            errors.append(f"{where}: ссылка на несуществующий фрагмент {fid}")
            return
        p = book.fragments[fid][0] + off
        if not 0 <= p < len(flow0):
            errors.append(f"{where}: ссылка за пределы текста")

    for i, part in enumerate(book.parts):
        where = f"Файл {i}"
        try:
            root = etree.fromstring(part, _STRICT)
            if etree.QName(root).localname != "html":
                errors.append(f"{where}: корневой элемент не html")
        except Exception as exc:
            errors.append(f"{where}: XML не разбирается ({exc})")
            continue
        for m in _POS_RE.finditer(part):
            fid, off = int(m.group(1), 32), int(m.group(2), 32)
            check_pos(fid, off, where)
            if 0 <= fid < nfrag:
                ins = book.fragments[fid][0] + off
                fno = book.fragments[fid][2]
                local = ins - book.part_starts[fno]
                target = book.parts[fno] if 0 <= fno < len(book.parts) else b""
                if not (0 <= local < len(target) and target[local:local + 1] == b"<"):
                    errors.append(f"{where}: ссылка указывает не на начало тега")
        for m in _EMBED_RE.finditer(part):
            idx = int(m.group(1), 32)
            if not 1 <= idx <= nres or not _is_image(book.resources[idx - 1]):
                errors.append(f"{where}: ссылка на отсутствующую картинку {idx}")
        for m in _FLOW_RE.finditer(part):
            idx = int(m.group(1), 32)
            if not 1 <= idx < nflows:
                errors.append(f"{where}: ссылка на отсутствующий поток {idx}")

    for e in book.ncx:
        if len(e["pos_fid"]) != 2:
            errors.append(f"Оглавление: у пункта {e['label']} нет позиции")
            continue
        check_pos(e["pos_fid"][0], e["pos_fid"][1], "Оглавление")
        if e["title"] is None:
            errors.append(f"Оглавление: у пункта {e['label']} нет названия")
        if e["offset"] is None or not 0 <= e["offset"] < len(flow0):
            errors.append(f"Оглавление: смещение пункта {e['label']} вне текста")
        for key in ("parent", "first_child", "last_child"):
            if e[key] is not None and not 0 <= e[key] < len(book.ncx):
                errors.append(f"Оглавление: неверная ссылка {key} у пункта {e['label']}")
    for g in book.guide:
        if len(g["pos_fid"]) != 2:
            errors.append(f"Guide: у пункта {g['type']} нет позиции")
        else:
            check_pos(g["pos_fid"][0], g["pos_fid"][1], "Guide")

    for code, label in ((201, "обложка"), (202, "миниатюра")):
        if code in book.exth:
            idx = struct.unpack(">L", book.exth[code][0])[0]
            if not 0 <= idx < nres or not _is_image(book.resources[idx]):
                errors.append(f"EXTH: {label} указывает на отсутствующую картинку")
    for i, res in enumerate(book.resources):
        if not _is_image(res):
            errors.append(f"Ресурс {i + 1} не является картинкой JPEG/PNG/GIF")
    return ValidationResult(not errors, tuple(errors))
