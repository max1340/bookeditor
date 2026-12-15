# -*- coding: utf-8 -*-
"""Запись только метаданных ``title-info`` в готовый FB2 (этап 3).

В отличие от ``xsd.write_fb2_file`` здесь НЕТ автоисправления структуры: документ парсится
строго, правится только ``title-info``, результат обязан пройти XSD, а ``body``/``binary``
после сериализации должны совпасть с исходными (каноническая форма). Любое расхождение —
отказ без записи. Перед первой правкой делается копия файла, замена атомарная.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

from lxml import etree

from app.core import library
from app.core.formats import xsd

NS_FB = "http://www.gribuser.ru/xml/fictionbook/2.0"


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _name(el) -> str:
    return xsd._local_name(el.tag) if hasattr(el, "tag") else ""


def _child(parent, name: str):
    for ch in parent:
        if _name(ch) == name:
            return ch
    return None


def _mk(parent, name: str, ns: str):
    tag = f"{{{ns}}}{name}" if ns else name
    return etree.SubElement(parent, tag)


def apply_title_info(root, *, title: str | None = None, first_name: str = "", last_name: str = "",
                     series: str = "", series_no: int | None = None, overwrite: bool = False) -> bool:
    """Правит ``title-info`` в дереве. Возвращает True, если что-то изменилось.

    Обычно автор задаётся только если у книги ещё нет автора с именем. При ``overwrite`` (откат
    правки в сохранённой сессии) автор и серия выставляются ровно как переданы, пустые убираются.
    """
    if xsd._local_name(root.tag) != "fictionbook":
        raise ValueError("Корневой элемент не FictionBook")
    ns = xsd._namespace(root.tag) if hasattr(xsd, "_namespace") else NS_FB
    desc = _child(root, "description")
    ti = _child(desc, "title-info") if desc is not None else None
    if ti is None:
        raise ValueError("В книге нет description/title-info")
    changed = False

    if title is not None and title.strip():
        bt = _child(ti, "book-title")
        if bt is None:
            bt = _mk(ti, "book-title", ns)
        if (bt.text or "").strip() != title.strip() or len(bt):
            for sub in list(bt):
                bt.remove(sub)
            bt.text = title.strip()
            changed = True

    if overwrite:
        authors = [c for c in ti if _name(c) == "author"]
        if not (first_name.strip() or last_name.strip()):
            for a in authors:
                for tag in ("first-name", "last-name"):
                    ch = _child(a, tag)
                    if ch is not None:
                        a.remove(ch)
                        changed = True
                if not len(a):
                    ti.remove(a)
        else:
            for a in authors[:1]:
                for tag, val in (("first-name", first_name), ("last-name", last_name)):
                    ch = _child(a, tag)
                    if val.strip():
                        if ch is None:
                            ch = _mk(a, tag, ns)
                        if (ch.text or "") != val.strip():
                            ch.text = val.strip()
                            changed = True
                    elif ch is not None:
                        a.remove(ch)
                        changed = True
                xsd._sort_children(a, xsd._ORDER_AUTHOR)
            first_name = last_name = ""  # дальше обычная ветка не нужна
        if not series.strip():
            for seq in [c for c in ti if _name(c) == "sequence"][:1]:
                ti.remove(seq)
                changed = True

    if first_name.strip() or last_name.strip():
        authors = [c for c in ti if _name(c) == "author"]
        def _full(a) -> str:
            fn_, ln_ = _child(a, "first-name"), _child(a, "last-name")
            return f"{xsd._text_of(fn_)} {xsd._text_of(ln_)}".strip()

        # Заглушки вроде Unknown Unknown считаются отсутствием автора
        has_named = any(library.normalize_author_display(_full(a)) != "Без автора" for a in authors)
        if not has_named:
            a = authors[0] if authors else _mk(ti, "author", ns)
            fn, ln = _child(a, "first-name"), _child(a, "last-name")
            if first_name.strip():
                if fn is None:
                    fn = etree.Element(f"{{{ns}}}first-name" if ns else "first-name")
                    a.insert(0, fn)
                fn.text = first_name.strip()
            if last_name.strip():
                if ln is None:
                    ln = _mk(a, "last-name", ns)
                ln.text = last_name.strip()
            xsd._sort_children(a, xsd._ORDER_AUTHOR)
            changed = True

    if series.strip():
        seq = _child(ti, "sequence")
        if seq is None:
            seq = _mk(ti, "sequence", ns)
        if seq.get("name") != series.strip():
            seq.set("name", series.strip())
            changed = True
        if series_no:
            if seq.get("number") != str(int(series_no)):
                seq.set("number", str(int(series_no)))
                changed = True

    if changed:
        xsd._sort_children(ti, xsd._ORDER_TITLE_INFO)
    return changed


def _content_digest(root) -> str:
    """Хэш канонической формы всех body и binary (чтобы доказать, что содержимое книги не менялось)."""
    h = hashlib.sha256()
    for el in root:
        if _name(el) in ("body", "binary"):
            h.update(etree.tostring(el, method="c14n"))
    return h.hexdigest()


def write_metadata_only(
    path: Path,
    *,
    backup_path: Path,
    title: str | None = None,
    first_name: str = "",
    last_name: str = "",
    series: str = "",
    series_no: int | None = None,
) -> dict:
    """Безопасно правит метаданные FB2-файла на месте.

    Возвращает ``{"ok", "message", "sha256_before", "sha256_after", "changed"}``; при отказе файл не тронут.
    """
    path = Path(path)
    res = {"ok": False, "message": "", "sha256_before": "", "sha256_after": "", "changed": False}
    try:
        raw = path.read_bytes()
    except OSError as exc:
        res["message"] = f"Не удалось прочитать файл книги: {exc}"
        return res
    res["sha256_before"] = hashlib.sha256(raw).hexdigest()
    try:
        root = xsd._parse_xml_bytes(raw)
    except Exception as exc:
        res["message"] = f"Файл не разобран как XML: {exc}"
        return res
    try:
        before_errors = xsd._schema_errors(root)
    except Exception as exc:
        res["message"] = f"Не удалось выполнить XSD-проверку: {exc}"
        return res
    if before_errors:
        res["message"] = "Книга не проходит XSD FictionBook, метаданные в файл не записаны"
        return res
    digest_before = _content_digest(root)
    try:
        changed = apply_title_info(
            root, title=title, first_name=first_name, last_name=last_name, series=series, series_no=series_no
        )
    except ValueError as exc:
        res["message"] = str(exc)
        return res
    if not changed:
        res.update(ok=True, message="Метаданные в файле уже совпадают", sha256_after=res["sha256_before"])
        return res

    out_bytes = etree.tostring(root.getroottree(), encoding="utf-8", xml_declaration=True)
    try:
        check_root = xsd._parse_xml_bytes(out_bytes)
        after_errors = xsd._schema_errors(check_root)
    except Exception as exc:
        res["message"] = f"Результат не прошёл проверку: {exc}"
        return res
    if after_errors:
        res["message"] = "После правки метаданных книга не проходит XSD, файл не изменён"
        return res
    if _content_digest(check_root) != digest_before:
        res["message"] = "Содержимое книги изменилось при сериализации, файл не изменён"
        return res

    backup_path = Path(backup_path)
    try:
        if not backup_path.exists():
            backup_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_b = backup_path.with_name(backup_path.name + ".tmp")
            shutil.copyfile(path, tmp_b)
            os.replace(tmp_b, backup_path)
        xsd._atomic_write_bytes(path, out_bytes)
    except OSError as exc:
        res["message"] = f"Не удалось записать файл: {exc}"
        return res
    res.update(ok=True, changed=True, message="Метаданные записаны в файл", sha256_after=hashlib.sha256(out_bytes).hexdigest())
    return res


def restore_from_backup(path: Path, backup_path: Path, *, expect_sha256: str) -> tuple[bool, str]:
    """Возвращает файл к копии, только если он не менялся после нашей записи (совпадает sha256)."""
    path, backup_path = Path(path), Path(backup_path)
    if not backup_path.is_file():
        return False, "Резервная копия файла не найдена"
    try:
        if file_sha256(path) != expect_sha256:
            return False, "Файл изменён после исправления, в нём оставлены новые метаданные"
        xsd._atomic_write_bytes(path, backup_path.read_bytes())
    except OSError as exc:
        return False, f"Не удалось вернуть файл: {exc}"
    return True, "Файл возвращён к исходному"
