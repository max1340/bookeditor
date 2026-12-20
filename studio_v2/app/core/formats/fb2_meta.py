# -*- coding: utf-8 -*-
"""Запись только метаданных ``title-info`` в готовый FB2 (этап 3).

В отличие от ``xsd.write_fb2_file`` здесь НЕТ автоисправления структуры: документ парсится
строго, правится только ``title-info``, результат обязан пройти XSD, а ``body``/``binary``
после сериализации должны совпасть с исходными (каноническая форма). Любое расхождение —
отказ без записи. Перед первой правкой делается копия файла, замена атомарная.
"""

from __future__ import annotations

import copy
import hashlib
import os
from pathlib import Path

from lxml import etree

from app.core import library, metadata_fix as mfix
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
            fn_, mn_, ln_ = _child(a, "first-name"), _child(a, "middle-name"), _child(a, "last-name")
            return " ".join(p for p in (xsd._text_of(fn_), xsd._text_of(mn_), xsd._text_of(ln_)) if p).strip()

        # Заглушки вроде Unknown Unknown считаются отсутствием автора;
        # сокращённого инициалами («Грошев Н.Г.») или в косвенном падеже («Николая Грошев»)
        # тоже разрешаем уточнить полным/нормализованным именем (без конфликта фамилий/инициалов).
        has_named = any(library.normalize_author_display(_full(a)) != "Без автора" for a in authors)
        proposed_author = f"{first_name.strip()} {last_name.strip()}".strip()
        can_replace_existing = False
        if has_named and len(authors) == 1 and proposed_author:
            cur_author = _full(authors[0])
            can_replace_existing = mfix.author_matches_existing(cur_author, proposed_author)

        if not has_named or can_replace_existing:
            a = authors[0] if authors else _mk(ti, "author", ns)
            fn, mn, ln = _child(a, "first-name"), _child(a, "middle-name"), _child(a, "last-name")
            new_fn_parts = first_name.strip().split()
            new_fn = new_fn_parts[0] if new_fn_parts else ""
            new_mn = " ".join(new_fn_parts[1:]) if len(new_fn_parts) > 1 else ""
            new_ln = last_name.strip()
            if new_fn:
                if fn is None:
                    fn = etree.Element(f"{{{ns}}}first-name" if ns else "first-name")
                    a.insert(0, fn)
                    changed = True
                if (fn.text or "").strip() != new_fn:
                    fn.text = new_fn
                    changed = True
            if new_mn:
                if mn is None:
                    mn = _mk(a, "middle-name", ns)
                    changed = True
                if (mn.text or "").strip() != new_mn:
                    mn.text = new_mn
                    changed = True
            elif can_replace_existing and mn is not None:
                mn_txt = xsd._text_of(mn).strip().rstrip(".")
                if len(mn_txt) <= 1:
                    a.remove(mn)
                    changed = True
            if new_ln:
                if ln is None:
                    ln = _mk(a, "last-name", ns)
                    changed = True
                if (ln.text or "").strip() != new_ln:
                    ln.text = new_ln
                    changed = True
            if not has_named:
                changed = True
            xsd._sort_children(a, xsd._ORDER_AUTHOR)

    if series.strip():
        seq = _child(ti, "sequence")
        if seq is None:
            seq = _mk(ti, "sequence", ns)
        if seq.get("name") != series.strip():
            seq.set("name", series.strip())
            changed = True
        if series_no:
            if isinstance(series_no, float) and not series_no.is_integer():
                no_str = format(series_no, "g")
            else:
                no_str = str(int(series_no))
            if seq.get("number") != no_str:
                seq.set("number", no_str)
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


content_digest = _content_digest


def _title_info(root):
    desc = _child(root, "description")
    return _child(desc, "title-info") if desc is not None else None


def read_title_info(root) -> dict:
    """Четыре поля диалога метаданных из ``title-info``: название, первый автор, первая серия и номер."""
    out = {"title": "", "first_name": "", "middle_name": "", "last_name": "", "nickname": "",
           "author": "", "series": "", "series_no": None}
    ti = _title_info(root) if root is not None else None
    if ti is None:
        return out
    bt = _child(ti, "book-title")
    if bt is not None:
        out["title"] = " ".join("".join(bt.itertext()).split())
    for a in ti:
        if _name(a) != "author":
            continue
        for tag, key in (("first-name", "first_name"), ("middle-name", "middle_name"),
                         ("last-name", "last_name"), ("nickname", "nickname")):
            out[key] = xsd._text_of(_child(a, tag))
        break
    full = " ".join(p for p in (out["first_name"], out["middle_name"], out["last_name"]) if p).strip()
    out["author"] = full or out["nickname"]
    seq = _child(ti, "sequence")
    if seq is not None:
        out["series"] = " ".join(str(seq.get("name") or "").split())
        raw_no = str(seq.get("number") or "").strip().replace(",", ".")
        if raw_no:
            try:
                f = float(raw_no)
                if f > 0:
                    out["series_no"] = int(f) if f == int(f) else f
            except ValueError:
                out["series_no"] = None
    return out


def set_title_info(root, *, title: str, author: tuple[str, str, str] | None = None,
                   series: str = "", series_no: int | None = None) -> bool:
    """Выставляет значения, подтверждённые пользователем, ровно как переданы (диалог «Сохранить»).

    ``author`` — ``(first, middle, last)`` или ``None`` (автора не трогать). Меняется только первый
    автор: имя, отчество и фамилия; псевдоним, сайт и почта остаются. Пустая серия убирает первую
    ``sequence``, пустой номер убирает атрибут ``number``. Возвращает True, если дерево изменилось.
    """
    if xsd._local_name(root.tag) != "fictionbook":
        raise ValueError("Корневой элемент не FictionBook")
    ns = xsd._namespace(root.tag) if hasattr(xsd, "_namespace") else NS_FB
    ti = _title_info(root)
    if ti is None:
        raise ValueError("В книге нет description/title-info")
    changed = False
    t = str(title or "").strip()
    if t:
        bt = _child(ti, "book-title")
        if bt is None:
            bt = _mk(ti, "book-title", ns)
        if (bt.text or "") != t or len(bt):
            for sub in list(bt):
                bt.remove(sub)
            bt.text = t
            changed = True

    if author is not None:
        first, middle, last = (str(x or "").strip() for x in author)
        authors = [c for c in ti if _name(c) == "author"]
        a = authors[0] if authors else _mk(ti, "author", ns)
        for tag, val in (("first-name", first), ("middle-name", middle), ("last-name", last)):
            ch = _child(a, tag)
            if val:
                if ch is None:
                    ch = _mk(a, tag, ns)
                    changed = True
                if (ch.text or "") != val or len(ch):
                    for sub in list(ch):
                        ch.remove(sub)
                    ch.text = val
                    changed = True
            elif ch is not None:
                a.remove(ch)
                changed = True
        xsd._sort_children(a, xsd._ORDER_AUTHOR)

    s = str(series or "").strip()
    seq = _child(ti, "sequence")
    if s:
        if seq is None:
            seq = _mk(ti, "sequence", ns)
            changed = True
        if seq.get("name") != s:
            seq.set("name", s)
            changed = True
        if series_no:
            if isinstance(series_no, float) and not series_no.is_integer():
                no_str = format(series_no, "g")
            else:
                no_str = str(int(series_no))
            if seq.get("number") != no_str:
                seq.set("number", no_str)
                changed = True
        elif seq.get("number") is not None:
            del seq.attrib["number"]
            changed = True
    elif seq is not None:
        ti.remove(seq)
        changed = True

    if changed:
        xsd._sort_children(ti, xsd._ORDER_TITLE_INFO)
    return changed


def transplant_title_info(dst_root, src_root) -> bool:
    """Заменяет ``title-info`` в ``dst_root`` копией из ``src_root`` (точные исходные метаданные)."""
    src_ti = _title_info(src_root)
    dst_desc = _child(dst_root, "description")
    dst_ti = _child(dst_desc, "title-info") if dst_desc is not None else None
    if src_ti is None or dst_ti is None:
        return False
    if etree.tostring(src_ti, method="c14n") == etree.tostring(dst_ti, method="c14n"):
        return False
    new_ti = copy.deepcopy(src_ti)
    new_ti.tail = dst_ti.tail
    dst_desc.replace(dst_ti, new_ti)
    return True


def _atomic_copy_bytes(path: Path, data: bytes) -> None:
    from .. import durable

    durable.write_bytes(path, data, track=False)


def ensure_revert_backup(backup_path: Path, pre_bytes: bytes) -> dict:
    """Готовит копию для отката метаданных перед новой записью.

    Правило: копия хранит «книгу с первыми исходными метаданными и ТЕКУЩИМ содержимым».
    - копии нет — пишется ``pre_bytes`` (то, что лежало бы в файле без правки метаданных);
    - копия есть и тело/binary совпадают — копия не меняется (первый оригинал, откат байт в байт);
    - копия есть, но книга с тех пор менялась (повторная обработка, сохранение с правками) — копия
      собирается заново: ``pre_bytes`` с пересаженным ``title-info`` старой копии; если это не
      удалось, копией становится ``pre_bytes``.

    Возвращает ``{"ok", "kept", "rebuilt", "original": dict|None, "sha256", "message"}``;
    ``original`` — метаданные, которые вернёт откат (``None`` — текущие из ``pre_bytes``).
    """
    backup_path = Path(backup_path)
    res = {"ok": False, "kept": False, "rebuilt": False, "original": None, "sha256": "", "message": ""}
    try:
        pre_root = xsd._parse_xml_bytes(pre_bytes)
    except Exception as exc:
        res["message"] = "Не удалось прочитать книгу, чтобы сделать резервную копию. Файл не изменён."
        return res
    data = pre_bytes
    if backup_path.is_file():
        try:
            old_bytes = backup_path.read_bytes()
            old_root = xsd._parse_xml_bytes(old_bytes)
        except Exception:
            old_root = None
        if old_root is not None and _content_digest(old_root) == _content_digest(pre_root):
            res.update(ok=True, kept=True, original=read_title_info(old_root),
                       sha256=hashlib.sha256(old_bytes).hexdigest())
            return res
        if old_root is not None:
            try:
                cand = copy.deepcopy(pre_root)
                transplant_title_info(cand, old_root)
                if not xsd._schema_errors(cand) and _content_digest(cand) == _content_digest(pre_root):
                    data = etree.tostring(cand.getroottree(), encoding="utf-8", xml_declaration=True)
                    res["original"] = read_title_info(old_root)
                    res["rebuilt"] = True
            except Exception:
                data = pre_bytes
    try:
        _atomic_copy_bytes(backup_path, data)
    except OSError as exc:
        res["message"] = "Не удалось сохранить резервную копию. Проверьте свободное место и доступ к папке. Файл не изменён."
        return res
    res.update(ok=True, sha256=hashlib.sha256(data).hexdigest())
    return res


def write_metadata_only(
    path: Path,
    *,
    backup_path: Path,
    title: str | None = None,
    first_name: str = "",
    last_name: str = "",
    series: str = "",
    series_no: int | None = None,
    exact: bool = False,
    author: tuple[str, str, str] | None = None,
) -> dict:
    """Безопасно правит метаданные FB2-файла на месте.

    ``exact=True`` — режим ручной правки: значения выставляются ровно как переданы
    (``author`` — ``(имя, отчество, фамилия)`` или ``None``, пустая серия убирает ``sequence``).
    Без него действуют мягкие правила автоисправления (``apply_title_info``).

    Возвращает ``{"ok", "message", "sha256_before", "sha256_after", "changed"}``; при отказе файл не тронут.
    """
    path = Path(path)
    res = {"ok": False, "message": "", "sha256_before": "", "sha256_after": "", "changed": False}
    try:
        raw = path.read_bytes()
    except OSError as exc:
        res["message"] = "Не удалось прочитать файл книги. Возможно, его переместили или он занят другой программой."
        return res
    res["sha256_before"] = hashlib.sha256(raw).hexdigest()
    try:
        root = xsd._parse_xml_bytes(raw)
    except Exception as exc:
        res["message"] = "Файл повреждён: структуру книги не удалось прочитать. Данные в файл не записаны."
        return res
    try:
        before_errors = xsd._schema_errors(root)
    except Exception as exc:
        res["message"] = "Не удалось проверить структуру книги. Данные в файл не записаны."
        return res
    if before_errors:
        res["message"] = "Структура книги не соответствует формату FB2. Данные в файл не записаны."
        return res
    digest_before = _content_digest(root)
    try:
        if exact:
            changed = set_title_info(
                root, title=str(title or ""), author=author, series=series, series_no=series_no
            )
        else:
            changed = apply_title_info(
                root, title=title, first_name=first_name, last_name=last_name, series=series, series_no=series_no
            )
    except ValueError as exc:
        res["message"] = str(exc)
        return res
    if not changed:
        res.update(ok=True, message="Данные книги в файле уже совпадают", sha256_after=res["sha256_before"])
        return res

    out_bytes = etree.tostring(root.getroottree(), encoding="utf-8", xml_declaration=True)
    try:
        check_root = xsd._parse_xml_bytes(out_bytes)
        after_errors = xsd._schema_errors(check_root)
    except Exception as exc:
        res["message"] = "Не удалось проверить результат правки. Файл не изменён."
        return res
    if after_errors:
        res["message"] = "После правки книга не соответствует формату FB2. Файл не изменён."
        return res
    if _content_digest(check_root) != digest_before:
        res["message"] = "При записи изменился бы текст книги. Файл не изменён."
        return res

    # Копия для отката: первый оригинал, но с содержимым, актуальным для этой записи
    # (после повторной обработки старая копия вернула бы старый текст книги).
    bk = ensure_revert_backup(Path(backup_path), raw)
    if not bk["ok"]:
        res["message"] = bk["message"] or "Не удалось сохранить резервную копию. Файл не изменён."
        return res
    try:
        xsd._atomic_write_bytes(path, out_bytes, crash_before="passport.after_backup",
                                crash_after="passport.after_file")
    except OSError as exc:
        res["message"] = "Не удалось записать файл. Закройте его в других программах и проверьте доступ к папке."
        return res
    res.update(ok=True, changed=True, message="Данные книги записаны в файл", sha256_after=hashlib.sha256(out_bytes).hexdigest())
    res["backup_original"] = bk["original"]
    return res


def _same_content(a: Path, b: Path) -> bool:
    try:
        return _content_digest(xsd._parse_xml_bytes(Path(a).read_bytes())) == _content_digest(
            xsd._parse_xml_bytes(Path(b).read_bytes())
        )
    except Exception:
        return False


def restore_title_info_from(path: Path, donor_path: Path) -> tuple[bool, str]:
    """Возвращает в файл ``title-info`` из копии, не трогая тело и binary (откат без потери правок)."""
    path, donor_path = Path(path), Path(donor_path)
    try:
        raw = path.read_bytes()
        root = xsd._parse_xml_bytes(raw)
        donor = xsd._parse_xml_bytes(donor_path.read_bytes())
    except Exception:
        return False, "Не удалось прочитать файл книги или его резервную копию"
    try:
        if xsd._schema_errors(root):
            return False, "Структура книги не соответствует формату FB2. Данные в файле не изменены."
        digest = _content_digest(root)
        if not transplant_title_info(root, donor):
            return True, "Данные книги в файле уже исходные"
        out = etree.tostring(root.getroottree(), encoding="utf-8", xml_declaration=True)
        check = xsd._parse_xml_bytes(out)
        if xsd._schema_errors(check) or _content_digest(check) != digest:
            return False, "Вернуть исходные данные без изменения текста книги не удалось. Файл не изменён."
        xsd._atomic_write_bytes(path, out)
    except OSError:
        return False, "Не удалось записать файл. Закройте его в других программах и проверьте доступ к папке."
    except Exception:
        return False, "Не удалось вернуть исходные данные книги в файле"
    return True, "В файл возвращены исходные данные книги, текст не изменён"


def restore_from_backup(path: Path, backup_path: Path, *, expect_sha256: str,
                        require_same_content: bool = False) -> tuple[bool, str]:
    """Возвращает файл к копии, только если он не менялся после нашей записи (совпадает sha256).

    ``require_same_content``: дополнительно требуется совпадение тела и binary с копией; иначе
    побайтовый откат унёс бы правки текста, сделанные после копии.
    """
    path, backup_path = Path(path), Path(backup_path)
    if not backup_path.is_file():
        return False, "Резервная копия файла не найдена"
    try:
        if file_sha256(path) != expect_sha256:
            return False, "Файл был изменён после исправления, поэтому новые данные в нём оставлены"
        if require_same_content and not _same_content(path, backup_path):
            return False, "Текст книги изменился после создания копии. Откат остановлен, чтобы не потерять правки"
        xsd._atomic_write_bytes(path, backup_path.read_bytes())
    except OSError:
        return False, "Не удалось вернуть файл. Закройте его в других программах и проверьте доступ к папке."
    return True, "Файл возвращён к исходному"
