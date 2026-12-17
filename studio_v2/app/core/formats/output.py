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

from ..i18n import tr
from ._staging import discard_part, new_part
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
        os.replace(staging, target_p)
        staging = None
        return dataclasses.replace(res, path=target_p)
    except Exception as exc:  # экспорт не должен ронять сохранение книги
        _log.warning("Экспорт в %s не удался: %s", fid, type(exc).__name__)
        return ExportResult(
            ok=False,
            message=f"Не удалось собрать {fmt_registry.output_label(fid)}.",
            errors=(f"{type(exc).__name__}: {exc}",),
        )
    finally:
        discard_part(staging)


def save_projection(path: Path | str, text: str) -> bool:
    """Атомарно пишет рабочую копию нативного EPUB."""
    target = Path(path)
    part = None
    try:
        part = new_part(target)
        part.write_bytes(text.encode("utf-8"))
        os.replace(part, target)
        part = None
        return True
    except OSError as exc:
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
    from .epub_native import NativeExportResult, file_sha256, revert_skipped, write_native_epub
    from .epub_native.document import projection_to_xml
    from .epub_native.writer import _parse_projection

    target_p, work = Path(target), Path(work_path)
    staged = None
    previous = None
    work_written = False
    xml_text = projection_xml

    def failure(res):
        return fbs.Fb2SaveResult(
            ok=False, valid=True, path=None, target_path=target_p,
            errors=tuple(res.errors) or (res.message,), message=res.message,
        ), res

    try:
        # Сначала проверяем всю книгу. Прошлая версия work нужна до успешной замены EPUB.
        staged = new_part(target_p)
        res = write_native_epub(baseline, projection_xml, staged, fallback_title=fallback_title,
                                lang=lang, allow_skipped=allow_skipped)
        if not res.ok:
            return failure(res)
        if res.skipped:
            root = _parse_projection(projection_xml)
            revert_skipped(root, list(res.skipped))
            xml_text = projection_to_xml(root.getroottree())
        if work.exists():
            previous = work.read_bytes()
        if not save_projection(work, xml_text):
            return failure(NativeExportResult(False, message=tr("epub.native.work_failed", lang)))
        work_written = True
        if expected_target_sha and file_sha256(target_p) != expected_target_sha:
            return failure(NativeExportResult(False, message=tr("epub.native.changed", lang)))
        os.replace(staged, target_p)
        staged = None
        res.path = target_p
        res.message = tr("epub.native.saved", lang, name=target_p.name)
        return fbs.Fb2SaveResult(
            ok=True, valid=True, path=target_p, target_path=target_p, xml_text=xml_text,
            message=res.message, actions=list(res.warnings),
        ), res
    except (OSError, ValueError) as exc:
        return failure(NativeExportResult(False, message=tr("epub.native.verify_failed", lang),
                                          errors=(f"{type(exc).__name__}: {exc}",)))
    finally:
        if staged is not None and work_written and previous is not None:
            # При первой ошибке экспорта оставляем черновик для Retry. Если уже была
            # рабочая версия, восстанавливаем её, а новый XML остаётся в памяти очереди.
            try:
                if not save_projection(work, previous.decode("utf-8")):
                    _log.error("Не удалось восстановить рабочую копию EPUB")
            except UnicodeDecodeError:
                _log.error("Неверная кодировка предыдущей рабочей копии EPUB")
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
        )
    actions = list(res.actions) + [w for w in exp.warnings]
    return dataclasses.replace(
        res,
        path=exp.path or target_p,
        target_path=target_p,
        actions=actions,
        message=f"Сохранено в {target_p.name}",
    )
