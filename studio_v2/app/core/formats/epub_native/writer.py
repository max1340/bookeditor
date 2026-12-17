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
from .._staging import discard_part, new_part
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
        os.replace(part, target_p)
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
