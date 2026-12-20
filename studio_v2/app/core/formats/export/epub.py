# -*- coding: utf-8 -*-
"""Запись EPUB 3 (с toc.ncx для старых читалок) из ``EbookPackage`` и проверка результата."""

from __future__ import annotations

import logging
import os
import re
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import unquote
from xml.sax.saxutils import escape, quoteattr

from lxml import etree

from ... import diskspace
from .._staging import discard_part, new_part, replace_with_retry
from ..base import ValidationResult
from .fb2_to_xhtml import fb2_to_package
from .package import (
    EPUB_NS,
    XHTML_NS,
    EbookPackage,
    ExportResult,
    TocEntry,
    chapter_document,
)

_log = logging.getLogger(__name__)

OPF_NS ="http://www.idpf.org/2007/opf"
NCX_NS = "http://www.daisy.org/z3986/2005/ncx/"
DC_NS = "http://purl.org/dc/elements/1.1/"
CONTAINER_NS = "urn:oasis:names:tc:opendocument:xmlns:container"

PACKAGE_DIR = "OEBPS"
OPF_PATH = f"{PACKAGE_DIR}/content.opf"
CSS_HREF = "css/style.css"
# Фиксированная дата записей в архиве: повторный экспорт даёт тот же файл побайтно
_ZIP_DATE = (2010, 1, 1, 0, 0, 0)

_CTRL_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
_NAV_LABEL = {"ru": "Содержание", "en": "Contents"}


def _x(s: str) -> str:
    return escape(_CTRL_RE.sub("", s or ""))


def _qa(s: str) -> str:
    return quoteattr(_CTRL_RE.sub("", s or ""))


# ---------------------------------------------------------------------------
# Генерация служебных файлов
# ---------------------------------------------------------------------------


def _container_xml() -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<container version="1.0" xmlns="{CONTAINER_NS}">\n'
        "  <rootfiles>\n"
        f'    <rootfile full-path="{OPF_PATH}" media-type="application/oebps-package+xml"/>\n'
        "  </rootfiles>\n"
        "</container>\n"
    )


def _opf(pkg: EbookPackage) -> str:
    lines: list[str] = [
        '<?xml version="1.0" encoding="utf-8"?>',
        f'<package xmlns="{OPF_NS}" version="3.0" unique-identifier="bookid" xml:lang={_qa(pkg.lang)}>',
        f'<metadata xmlns:dc="{DC_NS}">',
        f'<dc:identifier id="bookid">{_x(pkg.identifier)}</dc:identifier>',
        f'<dc:title id="title">{_x(pkg.title)}</dc:title>',
        f"<dc:language>{_x(pkg.lang)}</dc:language>",
    ]
    for i, a in enumerate(pkg.authors, 1):
        lines.append(f'<dc:creator id="creator{i}">{_x(a.display)}</dc:creator>')
        lines.append(f'<meta refines="#creator{i}" property="role" scheme="marc:relators">aut</meta>')
        lines.append(f'<meta refines="#creator{i}" property="file-as">{_x(a.file_as)}</meta>')
    for i, a in enumerate(pkg.translators, 1):
        lines.append(f'<dc:contributor id="trans{i}">{_x(a.display)}</dc:contributor>')
        lines.append(f'<meta refines="#trans{i}" property="role" scheme="marc:relators">trl</meta>')
    if pkg.annotation:
        lines.append(f"<dc:description>{_x(pkg.annotation)}</dc:description>")
    if pkg.publisher:
        lines.append(f"<dc:publisher>{_x(pkg.publisher)}</dc:publisher>")
    if pkg.date:
        lines.append(f"<dc:date>{_x(pkg.date)}</dc:date>")
    lines.append(f'<meta property="dcterms:modified">{_x(pkg.modified)}</meta>')
    if pkg.series:
        lines.append(f'<meta property="belongs-to-collection" id="series1">{_x(pkg.series)}</meta>')
        lines.append('<meta refines="#series1" property="collection-type">series</meta>')
        if pkg.series_no:
            lines.append(f'<meta refines="#series1" property="group-position">{_x(pkg.series_no)}</meta>')
        lines.append(f'<meta name="calibre:series" content={_qa(pkg.series)}/>')
        if pkg.series_no:
            lines.append(f'<meta name="calibre:series_index" content={_qa(pkg.series_no)}/>')
    if pkg.cover is not None:
        lines.append(f'<meta name="cover" content={_qa(pkg.cover.id)}/>')
    lines.append("</metadata>")

    lines.append("<manifest>")
    lines.append('<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>')
    lines.append('<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>')
    lines.append(f'<item id="css" href="{CSS_HREF}" media-type="text/css"/>')
    for ch in pkg.chapters:
        lines.append(f'<item id={_qa(ch.id)} href={_qa(ch.href)} media-type="application/xhtml+xml"/>')
    for res in pkg.resources:
        props = ' properties="cover-image"' if res.is_cover else ""
        lines.append(f'<item id={_qa(res.id)} href={_qa(res.href)} media-type={_qa(res.media_type)}{props}/>')
    lines.append("</manifest>")

    lines.append('<spine toc="ncx">')
    for ch in pkg.chapters:
        lin = "" if ch.linear else ' linear="no"'
        lines.append(f"<itemref idref={_qa(ch.id)}{lin}/>")
    lines.append("</spine>")

    first_text = next((c for c in pkg.chapters if c.kind == "text"), None)
    refs: list[str] = []
    cover_ch = next((c for c in pkg.chapters if c.kind == "cover"), None)
    if cover_ch is not None:
        refs.append(f'<reference type="cover" title="Cover" href={_qa(cover_ch.href)}/>')
    if first_text is not None:
        refs.append(f'<reference type="text" title="Text" href={_qa(first_text.href)}/>')
    if refs:
        lines.append("<guide>")
        lines.extend(refs)
        lines.append("</guide>")
    lines.append("</package>")
    return "\n".join(lines) + "\n"


def _nav_list(entries: list[TocEntry], indent: int = 2) -> str:
    pad = "  " * indent
    out = [f"{pad}<ol>"]
    for e in entries:
        li = f"{pad}  <li><a href={_qa(e.href)}>{_x(e.title)}</a>"
        if e.children:
            out.append(li)
            out.append(_nav_list(e.children, indent + 2))
            out.append(f"{pad}  </li>")
        else:
            out.append(li + "</li>")
    out.append(f"{pad}</ol>")
    return "\n".join(out)


def _nav_xhtml(pkg: EbookPackage) -> str:
    label = _NAV_LABEL["ru" if pkg.lang.lower().startswith("ru") else "en"]
    cover_ch = next((c for c in pkg.chapters if c.kind == "cover"), None)
    first_text = next((c for c in pkg.chapters if c.kind == "text"), None)
    landmarks: list[str] = []
    if cover_ch is not None:
        landmarks.append(f'      <li><a epub:type="cover" href={_qa(cover_ch.href)}>Cover</a></li>')
    if first_text is not None:
        landmarks.append(f'      <li><a epub:type="bodymatter" href={_qa(first_text.href)}>Start</a></li>')
    lm = ""
    if landmarks:
        lm = (
            '  <nav epub:type="landmarks" hidden="hidden">\n    <ol>\n'
            + "\n".join(landmarks)
            + "\n    </ol>\n  </nav>\n"
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        f'<html xmlns="{XHTML_NS}" xmlns:epub="{EPUB_NS}" lang={_qa(pkg.lang)} xml:lang={_qa(pkg.lang)}>\n'
        f"<head>\n  <meta charset=\"utf-8\"/>\n  <title>{_x(label)}</title>\n</head>\n"
        "<body>\n"
        f'  <nav epub:type="toc" id="toc">\n    <h1>{_x(label)}</h1>\n{_nav_list(pkg.toc, 2)}\n  </nav>\n'
        f"{lm}"
        "</body>\n</html>\n"
    )


def _toc_depth(entries: list[TocEntry]) -> int:
    if not entries:
        return 1
    return 1 + max((_toc_depth(e.children) if e.children else 0) for e in entries)


def _ncx(pkg: EbookPackage) -> str:
    counter = [0]

    def points(entries: list[TocEntry], indent: int) -> str:
        pad = "  " * indent
        out: list[str] = []
        for e in entries:
            counter[0] += 1
            n = counter[0]
            out.append(f'{pad}<navPoint id="np{n}" playOrder="{n}">')
            out.append(f"{pad}  <navLabel><text>{_x(e.title)}</text></navLabel>")
            out.append(f"{pad}  <content src={_qa(e.href)}/>")
            if e.children:
                out.append(points(e.children, indent + 1))
            out.append(f"{pad}</navPoint>")
        return "\n".join(out)

    author = pkg.author_line
    doc_author = f"<docAuthor><text>{_x(author)}</text></docAuthor>\n" if author else ""
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<ncx xmlns="{NCX_NS}" version="2005-1" xml:lang={_qa(pkg.lang)}>\n'
        "<head>\n"
        f'  <meta name="dtb:uid" content={_qa(pkg.identifier)}/>\n'
        f'  <meta name="dtb:depth" content="{_toc_depth(pkg.toc)}"/>\n'
        '  <meta name="dtb:totalPageCount" content="0"/>\n'
        '  <meta name="dtb:maxPageNumber" content="0"/>\n'
        "</head>\n"
        f"<docTitle><text>{_x(pkg.title)}</text></docTitle>\n"
        f"{doc_author}"
        f"<navMap>\n{points(pkg.toc, 1)}\n</navMap>\n"
        "</ncx>\n"
    )


# ---------------------------------------------------------------------------
# Запись архива
# ---------------------------------------------------------------------------


def _zip_write(zf: zipfile.ZipFile, name: str, data: bytes, *, stored: bool = False) -> None:
    info = zipfile.ZipInfo(name, date_time=_ZIP_DATE)
    info.compress_type = zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    zf.writestr(info, data)


def build_epub(pkg: EbookPackage, target: Path | str) -> ExportResult:
    """Записывает EPUB в ``target`` (через временный файл) и возвращает итог без проверки."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = new_part(target)
    try:
        with zipfile.ZipFile(tmp, "w") as zf:
            _zip_write(zf, "mimetype", b"application/epub+zip", stored=True)
            _zip_write(zf, "META-INF/container.xml", _container_xml().encode("utf-8"))
            _zip_write(zf, OPF_PATH, _opf(pkg).encode("utf-8"))
            _zip_write(zf, f"{PACKAGE_DIR}/nav.xhtml", _nav_xhtml(pkg).encode("utf-8"))
            _zip_write(zf, f"{PACKAGE_DIR}/toc.ncx", _ncx(pkg).encode("utf-8"))
            _zip_write(zf, f"{PACKAGE_DIR}/{CSS_HREF}", pkg.css.encode("utf-8"))
            for ch in pkg.chapters:
                _zip_write(zf, f"{PACKAGE_DIR}/{ch.href}", chapter_document(pkg, ch, CSS_HREF).encode("utf-8"))
            for res in pkg.resources:
                _zip_write(zf, f"{PACKAGE_DIR}/{res.href}", res.data)
        replace_with_retry(tmp, target, track=False)  # target здесь — .part конвертера, не итоговый файл
    except Exception as exc:
        discard_part(tmp)
        _log.warning("Запись EPUB не удалась: %s: %s", type(exc).__name__, exc)
        return ExportResult(False, None, 0, "Не удалось записать EPUB. Проверьте свободное место и доступ к папке.",
                            warnings=tuple(pkg.warnings), error_kind=diskspace.error_kind(exc))
    size = target.stat().st_size
    return ExportResult(True, target, size, "EPUB собран", warnings=tuple(pkg.warnings))


def export_epub(
    source,
    target: Path | str,
    *,
    fallback_title: str = "",
    modified: str | None = None,
) -> ExportResult:
    """FB2 (корень, текст, байты или путь) → проверенный EPUB в ``target``.

    Если самопроверка нашла ошибки, файл удаляется и возвращается ``ok=False``
    (рабочий FB2 при этом не затрагивается).
    """
    try:
        pkg = fb2_to_package(source, fallback_title=fallback_title, modified=modified)
    except Exception as exc:
        _log.warning("Подготовка книги для EPUB не удалась: %s: %s", type(exc).__name__, exc)
        reason = str(exc) if isinstance(exc, ValueError) else ""
        message = f"Не удалось подготовить книгу для EPUB: {reason}." if reason else "Не удалось подготовить книгу для EPUB. Подробности записаны в журнал."
        return ExportResult(False, None, 0, message)
    res = build_epub(pkg, target)
    if not res.ok:
        return res
    check = validate_epub(res.path)
    if not check.ok:
        try:
            Path(res.path).unlink()
        except OSError:
            pass
        return ExportResult(
            False, None, 0, "EPUB не прошёл проверку структуры",
            errors=check.errors, warnings=res.warnings,
        )
    return res


# ---------------------------------------------------------------------------
# Самопроверка EPUB
# ---------------------------------------------------------------------------

_STRICT = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)


def _q(ns: str, tag: str) -> str:
    return f"{{{ns}}}{tag}"


def validate_epub(path: Path | str) -> ValidationResult:
    """Структурная проверка: архив, OPF, манифест, spine, оглавление, ссылки и якоря."""
    errors: list[str] = []
    path = Path(path)
    try:
        zf = zipfile.ZipFile(path)
    except Exception as exc:
        return ValidationResult(False, (f"Архив не открывается: {exc}",))

    with zf:
        names = zf.namelist()
        infos = zf.infolist()
        if not infos or infos[0].filename != "mimetype":
            errors.append("Первой записью архива должен быть mimetype")
        else:
            if infos[0].compress_type != zipfile.ZIP_STORED:
                errors.append("mimetype должен храниться без сжатия")
            if zf.read("mimetype") != b"application/epub+zip":
                errors.append("Неверное содержимое mimetype")
        if len(set(names)) != len(names):
            errors.append("В архиве повторяются имена файлов")

        try:
            container = etree.fromstring(zf.read("META-INF/container.xml"), _STRICT)
            rootfile = container.find(f".//{_q(CONTAINER_NS, 'rootfile')}")
            opf_path = rootfile.get("full-path") if rootfile is not None else ""
        except Exception as exc:
            return ValidationResult(False, tuple(errors) + (f"container.xml: {exc}",))
        if not opf_path or opf_path not in names:
            return ValidationResult(False, tuple(errors) + ("Файл пакета (OPF) не найден",))

        try:
            opf = etree.fromstring(zf.read(opf_path), _STRICT)
        except Exception as exc:
            return ValidationResult(False, tuple(errors) + (f"OPF не разбирается: {exc}",))
        base = PurePosixPath(opf_path).parent

        def resolve(href: str, rel_to: PurePosixPath = base) -> str:
            href = unquote(href.split("#", 1)[0])
            parts: list[str] = []
            for p in (rel_to / href).parts:
                if p == "..":
                    if parts:
                        parts.pop()
                elif p not in (".", ""):
                    parts.append(p)
            return "/".join(parts)

        md = opf.find(_q(OPF_NS, "metadata"))
        if md is None:
            errors.append("В OPF нет metadata")
        else:
            for tag, label in (("identifier", "идентификатор"), ("title", "название"), ("language", "язык")):
                el = md.find(_q(DC_NS, tag))
                if el is None or not (el.text or "").strip():
                    errors.append(f"В метаданных нет поля: {label}")
            if not any(m.get("property") == "dcterms:modified" for m in md.iter(_q(OPF_NS, "meta"))):
                errors.append("В метаданных нет dcterms:modified")

        manifest = opf.find(_q(OPF_NS, "manifest"))
        spine = opf.find(_q(OPF_NS, "spine"))
        if manifest is None or spine is None:
            return ValidationResult(False, tuple(errors) + ("В OPF нет manifest или spine",))

        items: dict[str, etree._Element] = {}
        declared: set[str] = set()
        for it in manifest.findall(_q(OPF_NS, "item")):
            iid = it.get("id") or ""
            if not iid or iid in items:
                errors.append(f"Повторяющийся или пустой id в манифесте: {iid!r}")
            items[iid] = it
            full = resolve(it.get("href") or "")
            declared.add(full)
            if full not in names:
                errors.append(f"Файл из манифеста отсутствует: {it.get('href')}")

        refs = spine.findall(_q(OPF_NS, "itemref"))
        if not refs:
            errors.append("Spine пуст")
        for ref in refs:
            if (ref.get("idref") or "") not in items:
                errors.append(f"Spine ссылается на неизвестный id: {ref.get('idref')}")
        ncx_id = spine.get("toc") or ""
        if ncx_id and ncx_id not in items:
            errors.append("Атрибут toc у spine указывает на неизвестный id")
        if not any("nav" in (it.get("properties") or "").split() for it in items.values()):
            errors.append("В манифесте нет документа навигации (properties=nav)")
        cover_meta = None
        if md is not None:
            for m in md.iter(_q(OPF_NS, "meta")):
                if m.get("name") == "cover":
                    cover_meta = m.get("content")
        if cover_meta and cover_meta not in items:
            errors.append("meta cover указывает на неизвестный id")

        for n in names:
            if n == "mimetype" or n.startswith("META-INF/") or n == opf_path or n.endswith("/"):
                continue
            if n not in declared:
                errors.append(f"Файл не заявлен в манифесте: {n}")

        # Содержимое XHTML / NCX: корректный XML, уникальные id, ссылки и якоря
        ids_by_file: dict[str, set[str]] = {}
        links: list[tuple[str, str]] = []   # (файл-источник, ссылка)
        for it in items.values():
            href = it.get("href") or ""
            full = resolve(href)
            mt = it.get("media-type") or ""
            if full not in names:
                continue
            if mt == "application/xhtml+xml":
                try:
                    doc = etree.fromstring(zf.read(full), _STRICT)
                except Exception as exc:
                    errors.append(f"{href}: XML не разбирается ({exc})")
                    continue
                seen: set[str] = set()
                for el in doc.iter():
                    if not isinstance(el.tag, str):
                        continue
                    eid = el.get("id")
                    if eid:
                        if eid in seen:
                            errors.append(f"{href}: повторяющийся id {eid!r}")
                        seen.add(eid)
                    tag = el.tag.rsplit("}", 1)[-1]
                    if tag == "a" and el.get("href"):
                        links.append((full, el.get("href")))
                    elif tag == "img" and el.get("src"):
                        links.append((full, el.get("src")))
                    elif tag == "link" and el.get("href"):
                        links.append((full, el.get("href")))
                ids_by_file[full] = seen
            elif mt == "application/x-dtbncx+xml":
                try:
                    ncx = etree.fromstring(zf.read(full), _STRICT)
                except Exception as exc:
                    errors.append(f"{href}: XML не разбирается ({exc})")
                    continue
                for c in ncx.iter(_q(NCX_NS, "content")):
                    if c.get("src"):
                        links.append((full, c.get("src")))

        # Ссылки из nav.xhtml уже попали в links; проверяем адресаты
        for src_file, raw in links:
            if re.match(r"^[A-Za-z][A-Za-z0-9+.\-]*:", raw):
                continue  # внешние ссылки (https:, mailto:)
            target_part, _, frag = raw.partition("#")
            target = src_file if not target_part else resolve(target_part, PurePosixPath(src_file).parent)
            if target not in names:
                errors.append(f"{src_file}: ссылка на отсутствующий файл {raw}")
                continue
            if frag and target in ids_by_file and unquote(frag) not in ids_by_file[target]:
                errors.append(f"{src_file}: ссылка на отсутствующий якорь {raw}")

    return ValidationResult(not errors, tuple(errors))
