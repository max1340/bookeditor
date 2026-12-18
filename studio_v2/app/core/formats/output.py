# -*- coding: utf-8 -*-
"""Запись готовой книги в выбранный формат (FB2 / EPUB / AZW3).

FB2 остаётся рабочим форматом: любой результат сначала проходит обычную запись и
XSD-проверку FB2 (``write_fb2_file``). Для EPUB/AZW3 эта проверенная копия лежит в
рабочей папке (``work/<id>.fb2``), а итоговый файл собирается из неё экспортом.
Так правки текста, метаданных и повторные конвертации всегда идут от одного FB2.

Модуль чистый: без сервера, окон и сети.
"""

from __future__ import annotations

import dataclasses
import logging
import os
from pathlib import Path
from typing import Callable

from .. import diskspace
from ..i18n import tr
from ..durable import crash_point
from ._staging import discard_part, new_part, notify_replace, replace_with_retry, win_long_path
from . import registry as fmt_registry
from . import xsd as fbs
from .export.azw3 import export_azw3
from .export.epub import export_epub
from .export.package import ExportResult

_log = logging.getLogger(__name__)

# Выключатель AZW3: пока False, формат не попадает в available_formats() и переключатель
# AZW3 в интерфейсе скрыт (книги с выбранным AZW3 сохраняются в FB2). Писатель проходит
# собственную самопроверку и проверку Calibre (чтение, конвертация, метаданные, обложка);
# ручная проверка на устройстве/приложении Kindle ещё не сделана — при проблемах там
# достаточно поставить здесь False.
AZW3_ENABLED = False

# Экспортёры по формату: (источник FB2, целевой файл, fallback_title) -> ExportResult.
_EXPORTERS: dict[str, Callable[..., ExportResult]] = {
    fmt_registry.EPUB: export_epub,
}
if AZW3_ENABLED:
    _EXPORTERS[fmt_registry.AZW3] = export_azw3


def is_available(fmt) -> bool:
    """Умеем ли мы сейчас записывать этот формат."""
    fid = fmt_registry.normalize_output_format(fmt)
    return fid == fmt_registry.FB2 or fid in _EXPORTERS


def available_formats() -> tuple[str, ...]:
    """Форматы результата, доступные в этой сборке (для интерфейса и настроек)."""
    return tuple(f for f in fmt_registry.OUTPUT_FORMATS if is_available(f))


def describe_available(lang: str = "ru") -> list[dict]:
    """Доступные форматы для интерфейса: id, подпись, расширение и короткая подсказка."""
    out = []
    for fid in available_formats():
        f = fmt_registry.get_output_format(fid)
        out.append({"id": f.id, "label": f.label, "ext": f.ext, "hint": fmt_registry.output_format_hint(fid, lang)})
    return out


def effective_format(fmt) -> str:
    """Формат, который реально будет записан: недоступный откатывается на FB2."""
    fid = fmt_registry.normalize_output_format(fmt)
    return fid if is_available(fid) else fmt_registry.FB2


def convert_file(source: Path | str, target: Path | str, fmt, *, fallback_title: str = "") -> ExportResult:
    """Собирает ``target`` в формате ``fmt`` из готового FB2-файла ``source``."""
    fid = fmt_registry.normalize_output_format(fmt)
    exporter = _EXPORTERS.get(fid)
    if exporter is None:
        return ExportResult(
            ok=False,
            message=f"Формат {fmt_registry.output_label(fid)} пока не поддерживается.",
        )
    target_p = Path(target)
    # Сначала собираем рядом, и только готовый проверенный файл заменяет прежний результат:
    # неудачный экспорт не должен портить уже сохранённую книгу.
    staging = None
    try:
        staging = new_part(target_p)
        res = exporter(Path(source), staging, fallback_title=fallback_title)
        if not res.ok:
            return res
        replace_with_retry(staging, win_long_path(target_p))
        staging = None
        return dataclasses.replace(res, path=target_p)
    except Exception as exc:  # экспорт не должен ронять сохранение книги
        _log.warning("Экспорт в %s не удался: %s", fid, type(exc).__name__)
        return ExportResult(
            ok=False,
            message=f"Не удалось собрать {fmt_registry.output_label(fid)}.",
            errors=(f"{type(exc).__name__}: {exc}",),
            error_kind=diskspace.error_kind(exc),
        )
    finally:
        discard_part(staging)


def copy_formats(source_format: str) -> tuple[str, ...]:
    """Направления экспорта, которым достаточно одного готового файла."""
    if source_format == fmt_registry.EPUB:
        return (fmt_registry.FB2,)
    if source_format == fmt_registry.FB2:
        return tuple(_EXPORTERS)
    return ()


def export_final_copy(source: Path, target: Path, *, lang: str = "ru") -> ExportResult:
    """Экспорт из итогового файла. Публикуем проверенную копию только под свободным именем."""
    from lxml import etree
    from .epub_native.archive import safe_xml_parser
    from .epub_native.projection import ATTR_SIG
    from .export.epub_to_fb2 import read_final_epub

    src = fmt_registry.source_format_of(source)
    dst = fmt_registry.source_format_of(target)
    if dst not in copy_formats(src):
        raise ValueError("Unsupported copy format")
    source, target = win_long_path(source), win_long_path(target)
    if os.path.lexists(target):
        raise FileExistsError(target)
    part = new_part(target)
    try:
        if src == fmt_registry.EPUB:
            root, warnings = read_final_epub(source)
            valid, xml, errors, _, _ = fbs.validate_or_fix_xml(root, fallback_title=source.stem)
            if not valid:
                return ExportResult(False, message=tr("copy.invalid_fb2", lang), errors=errors)
            part.write_bytes(xml.encode("utf-8"))
            result = ExportResult(True, size=part.stat().st_size, warnings=warnings)
        else:
            root = etree.fromstring(source.read_bytes(), safe_xml_parser())
            if etree.QName(root).localname != "FictionBook" or ATTR_SIG in root.attrib:
                raise ValueError("Expected final FB2")
            result = _EXPORTERS[dst](root, part, fallback_title=source.stem)
            if not result.ok:
                return dataclasses.replace(result, message=tr("copy.failed", lang))
        # Проверка exists до конвертации не защищает от параллельного создания файла.
        notify_replace(part, target)
        if os.name == "nt":
            os.rename(part, target)  # Windows: без флага REPLACE_EXISTING
        else:
            os.link(part, target)
        return dataclasses.replace(result, path=target)
    finally:
        discard_part(part)


def draft_projection_path(work_path: Path | str) -> Path:
    """Возвращает путь к черновику рабочей проекции рядом с подтверждённой копией."""
    p = Path(work_path)
    return p.with_name(p.stem + ".draft.fb2")


def save_projection(path: Path | str, text: str) -> bool:
    """Атомарно пишет и проверяет чтением рабочую копию нативного EPUB."""
    from lxml import etree
    from .epub_native.archive import safe_xml_parser
    from .epub_native.projection import ATTR_SIG

    target = win_long_path(path)
    part = None
    try:
        encoded = text.encode("utf-8")
        part = new_part(target)
        with open(part, "wb") as fh:
            fh.write(encoded)
            fh.flush()
            os.fsync(fh.fileno())
        raw = part.read_bytes()
        if raw != encoded:
            return False
        root = etree.fromstring(raw, safe_xml_parser())
        if ATTR_SIG in text and not root.get(ATTR_SIG):
            return False
        notify_replace(part, target)
        os.replace(part, target)
        part = None
        return True
    except (OSError, etree.XMLSyntaxError, ValueError) as exc:
        if diskspace.error_kind(exc):
            raise  # нет места / том пропал: вызывающий покажет причину, а не «рабочая копия не записана»
        _log.warning("Не удалось записать рабочую копию нативного EPUB: %s", type(exc).__name__)
        return False
    finally:
        discard_part(part)


def write_native_book(
    projection_xml: str,
    target: Path | str,
    *,
    baseline: Path | str,
    work_path: Path | str,
    fallback_title: str = "",
    lang: str = "ru",
    expected_target_sha: str = "",
    allow_skipped: bool = True,
):
    """Нативный EPUB → EPUB: правки проекции вносятся в копию исходного архива.

    Возвращает ``(Fb2SaveResult, NativeExportResult)``: первый — в том же виде, что и у
    ``write_book``; второй несёт счётчики и список непереносимых правок.

    Рабочая копия ``work_path`` хранит проекцию (это не FB2 для XSD, а внутренний слепок
    правок). Не удалось собрать — ``target`` не создаётся и не портится. Правки, которые
    нельзя перенести в разметку, возвращаются в проекции к исходному тексту: экран
    проверки всегда совпадает с тем, что лежит в файле.
    """
    from .epub_native import NativeExportResult, revert_skipped, write_native_epub
    from .epub_native.document import projection_to_xml
    from .epub_native.writer import _parse_projection, replace_epub

    target_p, work = Path(target), Path(work_path)
    draft = draft_projection_path(work)
    staged = None
    xml_text = projection_xml

    def failure(res, kind=""):
        return fbs.Fb2SaveResult(
            ok=False, valid=True, path=None, target_path=target_p,
            errors=tuple(res.errors) or (res.message,), message=res.message, error_kind=kind,
        ), res

    try:
        # Сначала собираем и проверяем EPUB во временный .part, затем пишем черновик .draft.fb2.
        # Подтверждённый work обновляется только ПОСЛЕ успешной замены целевого EPUB.
        staged = new_part(win_long_path(target_p))
        res = write_native_epub(baseline, projection_xml, staged, fallback_title=fallback_title,
                                lang=lang, allow_skipped=allow_skipped)
        if not res.ok:
            return failure(res)
        if res.skipped:
            root = _parse_projection(projection_xml)
            revert_skipped(root, list(res.skipped))
            xml_text = projection_to_xml(root.getroottree())
        if not save_projection(draft, xml_text):
            return failure(NativeExportResult(False, message=tr("epub.native.work_failed", lang)))
        crash_point("native.after_draft")
        if not replace_epub(staged, win_long_path(target_p), expected_target_sha):
            return failure(NativeExportResult(False, message=tr("epub.native.changed", lang)))
        staged = None
        crash_point("native.after_replace_epub")
        try:
            notify_replace(win_long_path(draft), win_long_path(work))
            os.replace(win_long_path(draft), win_long_path(work))
        except OSError as exc:
            _log.warning("Не удалось перенести черновик %s в %s: %s", draft.name, work.name, type(exc).__name__)
        crash_point("native.after_draft_move")
        res.path = target_p
        res.message = tr("epub.native.saved", lang, name=target_p.name)
        return fbs.Fb2SaveResult(
            ok=True, valid=True, path=target_p, target_path=target_p, xml_text=xml_text,
            message=res.message, actions=list(res.warnings),
        ), res
    except (OSError, ValueError) as exc:
        return failure(NativeExportResult(False, message=tr("epub.native.verify_failed", lang),
                                          errors=(f"{type(exc).__name__}: {exc}",)),
                       diskspace.error_kind(exc))
    finally:
        discard_part(staged)


def ensure_native_baseline(source: Path | str, expected_sha: str, dest: Path | str) -> Path | None:
    """Эталон исходного EPUB книги в служебной папке приложения (``baselines/<entry_id>.epub``).

    Черновик нативного EPUB живёт до «Сохранить» сколько угодно: исходник пользователя за это
    время могут переместить или изменить. Копия проверяется по SHA-256 и пишется атомарно;
    уже лежащая копия с тем же SHA не переписывается. ``None`` — копию сделать не удалось.
    """
    from .epub_native import file_sha256, find_baseline

    sha = str(expected_sha or "")
    dest_p = Path(dest)
    if not sha:
        return None
    if find_baseline([win_long_path(dest_p)], sha) is not None:
        return dest_p
    part = None
    try:
        src_p = win_long_path(source)
        if file_sha256(src_p) != sha:
            return None
        part = new_part(win_long_path(dest_p))
        with open(src_p, "rb") as fin, open(part, "wb") as fout:
            for chunk in iter(lambda: fin.read(1024 * 1024), b""):
                fout.write(chunk)
        if file_sha256(part) != sha:
            return None
        os.replace(part, win_long_path(dest_p))
        part = None
        return dest_p
    except OSError as exc:
        if diskspace.error_kind(exc):
            raise  # причина нужна пользователю: «нет места», а не «исходный EPUB не найден»
        _log.warning("Не удалось сохранить эталон EPUB для черновика: %s", type(exc).__name__)
        return None
    finally:
        discard_part(part)


def draft_native_book(
    projection_xml: str,
    *,
    baseline: Path | str,
    work_path: Path | str,
    fallback_title: str = "",
    lang: str = "ru",
):
    """Черновик нативного EPUB: пробная сборка без итогового файла.

    EPUB собирается тем же кодом, что и при сохранении, во временный ``.part`` в служебной
    папке и сразу удаляется: так непереносимые правки (``skipped``) находятся на этапе
    черновика. Они возвращаются в проекции к исходному тексту, проекция пишется в
    ``.draft.fb2`` рядом с ``work_path``. Возвращает ``(Fb2SaveResult, NativeExportResult)``;
    у успешного результата ``path is None`` (итогового файла нет), ``xml_text`` — проекция.
    """
    from .epub_native import NativeExportResult, revert_skipped, write_native_epub
    from .epub_native.document import projection_to_xml
    from .epub_native.writer import _parse_projection

    work = Path(work_path)
    draft = draft_projection_path(work)
    staged = None
    xml_text = projection_xml

    def failure(res, kind=""):
        return fbs.Fb2SaveResult(
            ok=False, valid=True, path=None, target_path=None,
            errors=tuple(res.errors) or (res.message,), message=res.message, error_kind=kind,
        ), res

    try:
        staged = new_part(win_long_path(draft))
        res = write_native_epub(baseline, projection_xml, staged, fallback_title=fallback_title,
                                lang=lang, allow_skipped=True)
        if not res.ok:
            save_projection(draft, projection_xml)  # правки не теряются: Retry/«Сохранить» начнут отсюда
            return failure(res)
        if res.skipped:
            root = _parse_projection(projection_xml)
            revert_skipped(root, list(res.skipped))
            xml_text = projection_to_xml(root.getroottree())
        if not save_projection(draft, xml_text):
            return failure(NativeExportResult(False, message=tr("epub.native.work_failed", lang)))
        res.path = None
        return fbs.Fb2SaveResult(
            ok=True, valid=True, path=None, target_path=None, xml_text=xml_text,
            message=tr("engine.draft_ready", lang), actions=list(res.warnings),
        ), res
    except (OSError, ValueError) as exc:
        return failure(NativeExportResult(False, message=tr("epub.native.verify_failed", lang),
                                          errors=(f"{type(exc).__name__}: {exc}",)),
                       diskspace.error_kind(exc))
    finally:
        discard_part(staged)


def write_book(
    xml_data,
    target: Path | str,
    *,
    fmt=fmt_registry.FB2,
    work_path: Path | str | None = None,
    fallback_title: str = "",
) -> fbs.Fb2SaveResult:
    """Проверяет FB2 и записывает книгу в ``target`` в формате ``fmt``.

    * FB2 — как раньше: ``write_fb2_file(xml_data, target)``.
    * EPUB/AZW3 — FB2 пишется в ``work_path`` (проверка XSD), затем собирается ``target``.
      ``work_path`` обязателен. Если сборка не удалась, ``target`` не создаётся и не
      портится (прежний результат остаётся), а рабочая FB2-копия сохраняется.

    Возвращает ``Fb2SaveResult``: ``path`` указывает на итоговый файл, ``xml_text`` —
    проверенный FB2 (его редактор и дальше показывает в предпросмотре).
    """
    fid = effective_format(fmt)
    if fid == fmt_registry.FB2:
        return fbs.write_fb2_file(xml_data, Path(target), fallback_title=fallback_title)
    if work_path is None:
        raise ValueError("Для записи не в FB2 нужна рабочая FB2-копия (work_path)")
    work = Path(work_path)
    res = fbs.write_fb2_file(xml_data, work, fallback_title=fallback_title)
    if not res.ok:
        return res
    exp = convert_file(res.path or work, target, fid, fallback_title=fallback_title)
    target_p = Path(target)
    if not exp.ok:
        detail = "; ".join(exp.errors[:3])
        return dataclasses.replace(
            res,
            ok=False,
            path=None,
            target_path=target_p,
            errors=tuple(exp.errors) or (exp.message,),
            message=(exp.message or f"Не удалось собрать {fmt_registry.output_label(fid)}.")
            + (f" ({detail})" if detail else ""),
            error_kind=exp.error_kind,
        )
    actions = list(res.actions) + [w for w in exp.warnings]
    return dataclasses.replace(
        res,
        path=exp.path or target_p,
        target_path=target_p,
        actions=actions,
        message=f"Сохранено в {target_p.name}",
    )
