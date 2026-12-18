# -*- coding: utf-8 -*-
"""Нейтральная модель книги для экспорта: из FB2 в EPUB и AZW3.

``EbookPackage`` — то, что остаётся от FB2 после конвертации в XHTML: метаданные,
главы (готовые XHTML-тела), ресурсы (картинки, CSS) и оглавление. Оба формата
(EPUB, AZW3) собираются из одной и той же модели, поэтому разметку FB2 → XHTML
пишем один раз (``fb2_to_xhtml.py``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

XHTML_NS = "http://www.w3.org/1999/xhtml"
EPUB_NS = "http://www.idpf.org/2007/ops"


@dataclass
class Author:
    """Автор или переводчик."""

    first: str = ""
    middle: str = ""
    last: str = ""
    nickname: str = ""

    @property
    def display(self) -> str:
        name = " ".join(p for p in (self.first, self.middle, self.last) if p).strip()
        return name or self.nickname

    @property
    def file_as(self) -> str:
        """«Фамилия, Имя Отчество» для сортировки; без фамилии — как отображается."""
        rest = " ".join(p for p in (self.first, self.middle) if p).strip()
        if self.last and rest:
            return f"{self.last}, {rest}"
        return self.last or rest or self.nickname


@dataclass
class Resource:
    """Файл внутри пакета (картинка, CSS). ``href`` — путь от корня пакета: ``images/img001.jpg``."""

    id: str
    href: str
    data: bytes
    media_type: str
    is_cover: bool = False


@dataclass
class Chapter:
    """Один XHTML-файл книги. ``href`` — путь от корня пакета: ``text/ch001.xhtml``."""

    id: str
    href: str
    title: str
    body_html: str
    kind: str = "text"       # text | cover | annotation | notes
    linear: bool = True


@dataclass
class TocEntry:
    """Пункт оглавления; ``href`` — путь от корня пакета, возможно с ``#фрагментом``."""

    title: str
    href: str
    children: list["TocEntry"] = field(default_factory=list)

    def flat(self) -> list["TocEntry"]:
        out = [self]
        for ch in self.children:
            out.extend(ch.flat())
        return out


@dataclass
class EbookPackage:
    """Книга, готовая к упаковке в EPUB или AZW3."""

    title: str = ""
    authors: list[Author] = field(default_factory=list)
    translators: list[Author] = field(default_factory=list)
    lang: str = "ru"
    annotation: str = ""             # простой текст для dc:description
    series: str = ""
    series_no: str = ""
    publisher: str = ""
    date: str = ""                   # дата издания (ГГГГ, ГГГГ-ММ, ГГГГ-ММ-ДД) или пусто
    identifier: str = ""             # urn:uuid:…
    modified: str = ""               # ГГГГ-ММ-ДДTЧЧ:ММ:ССZ
    cover: Resource | None = None
    chapters: list[Chapter] = field(default_factory=list)
    resources: list[Resource] = field(default_factory=list)   # картинки (включая обложку)
    css: str = ""
    toc: list[TocEntry] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def author_line(self) -> str:
        return ", ".join(a.display for a in self.authors if a.display)

    def chapter_by_href(self, href: str) -> Chapter | None:
        for ch in self.chapters:
            if ch.href == href:
                return ch
        return None


@dataclass
class ExportResult:
    """Итог экспорта в файл."""

    ok: bool
    path: Path | None = None
    size: int = 0
    message: str = ""
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    error_kind: str = ""  # "no_space" | "unavailable" — см. app.core.diskspace.error_kind


def relative_href(from_file: str, to_file: str) -> str:
    """Относительная ссылка между файлами пакета (оба пути от корня пакета, POSIX)."""
    a = from_file.split("/")[:-1]
    b = to_file.split("/")
    i = 0
    while i < len(a) and i < len(b) - 1 and a[i] == b[i]:
        i += 1
    return "/".join([".."] * (len(a) - i) + b[i:])


def chapter_document(pkg: EbookPackage, ch: Chapter, css_href: str = "css/style.css") -> str:
    """Полный XHTML-документ главы (общий для EPUB и для будущего AZW3)."""
    lang = escape(pkg.lang or "ru")
    css_rel = relative_href(ch.href, css_href)
    title = escape(ch.title or pkg.title or "")
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        f'<html xmlns="{XHTML_NS}" xmlns:epub="{EPUB_NS}" lang="{lang}" xml:lang="{lang}">\n'
        "<head>\n"
        '<meta charset="utf-8"/>\n'
        f"<title>{title}</title>\n"
        f'<link rel="stylesheet" type="text/css" href={quoteattr(css_rel)}/>\n'
        "</head>\n"
        f"<body>\n{ch.body_html}\n</body>\n"
        "</html>\n"
    )
