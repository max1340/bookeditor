# -*- coding: utf-8 -*-
"""Сборка итогового EPUB на основе исходного архива.

Все члены архива копируются как есть (содержимое побайтно); меняются только
затронутые главы и ``content.opf``. ``mimetype`` пишется первым без сжатия.
"""

from __future__ import annotations

import os
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

from ...i18n import tr
from .._staging import discard_part, new_part, replace_with_retry
from .archive import EpubArchive, file_sha256, is_unsafe_name, safe_xml_parser
from .errors import ERROR, WARNING, ImportIssue, NativeEpubError
from .opf import is_placeholder, parse_opf, patch_opf_metadata
from .reconcile import SkippedEdit, reconcile
from .xhtml import apply_patches, decode_document, tag_skeleton

MIMETYPE = b"application/epub+zip"


@dataclass
class NativeExportResult:
    ok: bool
    path: Path | None = None
    message: str = ""
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    changed_blocks: int = 0
    merged_blocks: int = 0
    skipped: tuple[SkippedEdit, ...] = ()
    metadata_written: tuple[str, ...] = ()
    issues: tuple[ImportIssue, ...] = field(default_factory=tuple)
    output_sha256: str = ""


def _parse_projection(xml_text: str):
    data = xml_text.encode("utf-8") if isinstance(xml_text, str) else bytes(xml_text)
    data = re.sub(rb"^\s*<\?xml[^>]*\?>", b"", data, count=1)
    return etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True))


def _expected_skeleton(original: str, removed: list[tuple[int, int]]) -> list[str]:
    return tag_skeleton(apply_patches(original, [(a, b, "") for a, b in removed]))


def _verify_xhtml(original: bytes, result: bytes) -> None:
    """Не требуем XML от исходного HTML, но не допускаем новых ошибок XML или потери якорей."""
    try:
        before = etree.fromstring(original, safe_xml_parser())
    except etree.XMLSyntaxError:
        return
    after = etree.fromstring(result, safe_xml_parser())

    def anchors(root):
        return [(k, v) for el in root.iter() for k, v in el.attrib.items()
                if k in ("id", "{http://www.w3.org/XML/1998/namespace}id", "name")]

    if anchors(before) != anchors(after):
        raise ValueError("XHTML anchors changed")


def write_native_epub(
    baseline_path: Path | str, projection_xml: str, target: Path | str, *, fallback_title: str = "",
    lang: str = "ru", expected_target_sha: str = "", allow_skipped: bool = True,
) -> NativeExportResult:
    target_p = Path(target)
    part = None
    try:
        root = _parse_projection(projection_xml)
        target_p.parent.mkdir(parents=True, exist_ok=True)
        with EpubArchive.open(baseline_path) as arch:
            opf = parse_opf(arch)
            rec = reconcile(arch, opf, root, fallback_title=fallback_title)
            if rec.skipped and not allow_skipped:
                msg = tr("epub.native.unmapped", lang, n=len(rec.skipped),
                         chapter=rec.skipped[0].chapter or rec.skipped[0].ref)
                return NativeExportResult(False, message=msg, errors=(msg,), skipped=tuple(rec.skipped))
            issues: list[ImportIssue] = list(arch.issues) + list(opf.issues) + list(rec.issues)

            replaced: dict[str, bytes] = {}
            apply_patches_text: dict[str, str] = {}
            for dp in rec.docs:
                new_text = apply_patches(dp.text, dp.patches)
                apply_patches_text[dp.member] = new_text
                if tag_skeleton(new_text) != _expected_skeleton(dp.text, dp.removed):
                    raise ValueError(f"markup changed in {dp.member}")
                replaced[dp.member] = new_text.encode(dp.encoding)

            written: list[str] = []
            if rec.meta_changes or rec.creators:
                new_opf, written = patch_opf_metadata(arch.read(opf.member), rec.meta_changes, creators=rec.creators)
                required = set(rec.meta_changes)
                required.update("author" if i == 0 else f"author{i + 1}"
                                for i, name in enumerate(rec.creators or []) if not is_placeholder(name))
                if required.difference(written):
                    raise ValueError("OPF metadata could not be safely updated")
                if written:
                    etree.fromstring(new_opf, etree.XMLParser(resolve_entities=False, no_network=True))
                    replaced[opf.member] = new_opf

            mt_name = arch.find("mimetype")
            fixed_mt = (
                mt_name is None or arch.names[0] != mt_name
                or arch.infos[mt_name].compress_type != zipfile.ZIP_STORED
                or arch.read(mt_name).strip() != MIMETYPE
            )
            if fixed_mt:
                issues.append(ImportIssue("mimetype_fixed", WARNING))

            part = new_part(target_p)
            with zipfile.ZipFile(part, "w") as out:
                zi = zipfile.ZipInfo("mimetype", arch.infos[mt_name].date_time if mt_name else (1980, 1, 1, 0, 0, 0))
                zi.compress_type = zipfile.ZIP_STORED
                out.writestr(zi, MIMETYPE if fixed_mt else arch.read(mt_name))
                for name in arch.names:
                    if name == mt_name or is_unsafe_name(name):
                        continue
                    info = arch.infos[name]
                    zi = zipfile.ZipInfo(name, info.date_time)
                    zi.compress_type = info.compress_type if info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) else zipfile.ZIP_DEFLATED
                    zi.external_attr, zi.create_system, zi.comment = info.external_attr, info.create_system, info.comment
                    out.writestr(zi, replaced[name] if name in replaced else arch.read(name))
                out.comment = arch.comment

            # проверка собранного файла: ничего не потеряно, неизменённые члены идентичны
            with EpubArchive.open(part) as built:
                expected = [n for n in arch.names if not is_unsafe_name(n)]
                if mt_name is None:
                    expected.append("mimetype")
                if sorted(built.names) != sorted(expected) or built.names[0] != "mimetype":
                    raise ValueError("archive members differ")
                for n in expected:
                    if n not in replaced and n != "mimetype" and built.infos[n].CRC != arch.infos[n].CRC:
                        raise ValueError(f"member changed: {n}")
                if [i.member for i in parse_opf(built).spine] != [i.member for i in opf.spine]:
                    raise ValueError("spine changed")
                # изменённые главы читаются обратно в тот же текст (кодировка не испорчена)
                for n, data in replaced.items():
                    if n == opf.member:
                        continue
                    raw = built.read(n)
                    _verify_xhtml(arch.read(n), raw)
                    back, _enc, _iss = decode_document(raw)
                    if back != apply_patches_text.get(n):
                        raise ValueError(f"encoding changed: {n}")
            output_sha = built.sha256
        if expected_target_sha and file_sha256(target_p) != expected_target_sha:
            return NativeExportResult(False, message=tr("epub.native.changed", lang), errors=("target_changed",))
        replace_with_retry(part, target_p)
        part = None
        summary = []
        if rec.skipped:
            n = len(rec.skipped)
            summary.append(tr("epub.native.skipped_summary", lang, n=n))
        return NativeExportResult(
            ok=True, path=target_p, message=tr("epub.native.saved", lang, name=target_p.name),
            output_sha256=output_sha,
            warnings=tuple(summary) + tuple(i.text(lang) for i in issues if i.severity == WARNING and i.code not in ("duplicate_member",)),
            changed_blocks=rec.changed_blocks, merged_blocks=rec.merged_blocks,
            skipped=tuple(rec.skipped), metadata_written=tuple(written), issues=tuple(issues),
        )
    except NativeEpubError as exc:
        return NativeExportResult(False, None,
                                  exc.issues[0].text(lang) if exc.issues else tr("epub.native.verify_failed", lang),
                                  (exc.code,), issues=exc.issues)
    except Exception as exc:  # сборка не должна ронять сохранение и портить прежний файл
        return NativeExportResult(False, None, tr("epub.native.verify_failed", lang),
                                  (f"{type(exc).__name__}: {exc}",))
    finally:
        discard_part(part)


def _norm(value) -> str:
    return " ".join(str(value or "").split())


def _metadata_changes(opf, *, title, authors, series, series_no) -> tuple[dict, list[str] | None]:
    """Какие поля OPF отличаются от желаемых (в тех же терминах, что и ``reconcile``)."""
    from ..fb2 import _is_placeholder_author
    from .opf import _fmt_index
    from .projection import opf_meta_view

    base = opf_meta_view(opf)
    changes: dict = {}
    t = _norm(title)
    if title is not None and t and not is_placeholder(t) and t != base["title"]:
        changes["title"] = t
    if series is not None:
        s = _norm(series)
        no = _fmt_index(str(series_no)) if s and series_no not in (None, "", 0) else ""
        cur = (_norm(opf.metadata.series), _fmt_index(opf.metadata.series_index) if opf.metadata.series else "")
        if (s, no) != cur and not (s == "" and cur[0] == ""):
            changes["series"] = (s, no)
    creators = None
    if authors is not None:
        wanted = [_norm(a) for a in authors if _norm(a)]
        if wanted and wanted != base["authors"]:
            # Те же слоты, что и при обычном сохранении нативного EPUB (reconcile)
            opf_pos = [i for i, cr in enumerate(opf.metadata.creators)
                       if not _is_placeholder_author(cr.file_as or cr.text)]
            sparse = [""] * max(len(opf.metadata.creators), 1)
            for k, name in enumerate(wanted):
                if k < len(base["authors"]) and name == base["authors"][k]:
                    continue
                slot = opf_pos[k] if k < len(opf_pos) else len(opf.metadata.creators) + k
                if slot >= len(sparse):
                    sparse.extend([""] * (slot + 1 - len(sparse)))
                sparse[slot] = name
            if any(sparse):
                creators = sparse
    return changes, creators


def write_metadata_only_epub(
    epub_path: Path | str, *, title: str | None = None, authors: list[str] | None = None,
    series: str | None = None, series_no=None, backup_path: Path | str | None = None,
    expected_sha256: str = "", lang: str = "ru",
) -> dict:
    """Записывает в готовый EPUB только метаданные ``content.opf`` (название, авторы, серия).

    Контракт:
    - ``None`` у поля — поле не трогать. ``series=""`` убирает серию (calibre и EPUB3-коллекцию),
      пустой ``series_no`` при заданной серии убирает номер. ``authors`` — новые имена по порядку;
      меняются только отличающиеся позиции (те же слоты ``dc:creator``, что и при обычном сохранении).
    - OPF правится точечно (``patch_opf_metadata``); каждый другой член архива переносится с тем же
      содержимым (сверка CRC), ``mimetype`` идёт первым без сжатия, spine не меняется, OPF остаётся
      валидным XML и после записи читается с запрошенными значениями.
    - Запись атомарная: новый архив собирается во временном ``.part`` рядом и подменяет файл через
      ``os.replace``. При любой ошибке (в т.ч. файл занят другим программой) исходный файл не тронут,
      а созданная этим вызовом копия ``backup_path`` удаляется.
    - ``backup_path``: если копии ещё нет, туда один раз кладётся файл до правки (первый оригинал).
    - ``expected_sha256``: если задан и файл с тех пор изменился, запись отменяется.

    Возвращает ``{"ok", "changed", "message", "sha256_before", "sha256_after", "written",
    "backup_created"}``; ``written`` — ключи OPF, которые реально изменились.
    """
    import shutil

    from .._staging import win_long_path

    target = win_long_path(Path(epub_path))
    res = {"ok": False, "changed": False, "message": "", "sha256_before": "", "sha256_after": "",
           "written": [], "backup_created": False}
    part = None
    backup_created: Path | None = None
    try:
        with EpubArchive.open(target) as arch:
            res["sha256_before"] = arch.sha256
            if expected_sha256 and arch.sha256 != expected_sha256:
                res["message"] = tr("epub.native.changed", lang)
                return res
            opf = parse_opf(arch)
            changes, creators = _metadata_changes(opf, title=title, authors=authors, series=series,
                                                  series_no=series_no)
            if not changes and not creators:
                res.update(ok=True, sha256_after=arch.sha256)
                return res
            new_opf, written = patch_opf_metadata(arch.read(opf.member), changes, creators=creators)
            required = set(changes)
            required.update("author" if i == 0 else f"author{i + 1}"
                            for i, name in enumerate(creators or []) if name and not is_placeholder(name))
            if required.difference(written):
                raise ValueError("OPF metadata could not be safely updated")
            etree.fromstring(new_opf, safe_xml_parser())

            mt_name = arch.find("mimetype")
            fixed_mt = (
                mt_name is None or arch.names[0] != mt_name
                or arch.infos[mt_name].compress_type != zipfile.ZIP_STORED
                or arch.read(mt_name).strip() != MIMETYPE
            )
            part = new_part(target)
            with zipfile.ZipFile(part, "w") as out:
                zi = zipfile.ZipInfo("mimetype", arch.infos[mt_name].date_time if mt_name else (1980, 1, 1, 0, 0, 0))
                zi.compress_type = zipfile.ZIP_STORED
                out.writestr(zi, MIMETYPE if fixed_mt else arch.read(mt_name))
                for name in arch.names:
                    if name == mt_name or is_unsafe_name(name):
                        continue
                    info = arch.infos[name]
                    zi = zipfile.ZipInfo(name, info.date_time)
                    zi.compress_type = (info.compress_type if info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                                        else zipfile.ZIP_DEFLATED)
                    zi.external_attr, zi.create_system, zi.comment = info.external_attr, info.create_system, info.comment
                    out.writestr(zi, new_opf if name == opf.member else arch.read(name))
                out.comment = arch.comment

            with EpubArchive.open(part) as built:
                expected = [n for n in arch.names if not is_unsafe_name(n)]
                if mt_name is None:
                    expected.append("mimetype")
                if sorted(built.names) != sorted(expected) or built.names[0] != "mimetype":
                    raise ValueError("archive members differ")
                for n in expected:
                    if n not in (opf.member, "mimetype") and built.infos[n].CRC != arch.infos[n].CRC:
                        raise ValueError(f"member changed: {n}")
                if built.read(opf.member) != new_opf:
                    raise ValueError("OPF differs after write")
                check = parse_opf(built)
                if [i.member for i in check.spine] != [i.member for i in opf.spine]:
                    raise ValueError("spine changed")
                after, after_creators = _metadata_changes(check, title=title, authors=authors, series=series,
                                                          series_no=series_no)
                if after or after_creators:
                    raise ValueError("OPF metadata not applied")
                res["sha256_after"] = built.sha256

        if backup_path:
            bk = win_long_path(Path(backup_path))
            if not bk.is_file():
                bk.parent.mkdir(parents=True, exist_ok=True)
                tmp = new_part(bk)
                try:
                    shutil.copyfile(target, tmp)
                    if file_sha256(tmp) != res["sha256_before"]:
                        raise ValueError("backup differs")
                    os.replace(tmp, bk)
                    tmp = None
                finally:
                    discard_part(tmp)
                backup_created = bk
                res["backup_created"] = True
        if file_sha256(target) != res["sha256_before"]:
            raise RuntimeError("target changed during write")
        replace_with_retry(part, target)
        part = None
        backup_created = None
        res.update(ok=True, changed=True, written=list(written),
                   message=tr("epub.native.saved", lang, name=Path(epub_path).name))
        return res
    except NativeEpubError as exc:
        res["message"] = exc.issues[0].text(lang) if exc.issues else tr("epub.native.verify_failed", lang)
    except PermissionError as exc:
        res["message"] = f"{tr('epub.native.verify_failed', lang)} ({type(exc).__name__}: {exc})"
    except Exception as exc:  # файл не должен портиться ни при какой ошибке
        res["message"] = tr("epub.native.verify_failed", lang)
        res["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        discard_part(part)
        if backup_created is not None:
            try:
                backup_created.unlink(missing_ok=True)
            except OSError:
                pass
    res["ok"] = False
    res["changed"] = False
    res["sha256_after"] = ""
    return res
