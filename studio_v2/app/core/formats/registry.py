# -*- coding: utf-8 -*-
"""Реестр форматов результата (FB2 / EPUB / AZW3).

Единое место, где живут идентификаторы, расширения и подписи форматов вывода,
чтобы по коду не плодились жёсткие ``".fb2"``. FB2 остаётся внутренним рабочим
форматом пайплайна; EPUB и AZW3 получаются экспортом из готового FB2.

Модуль чистый: без импорта движка, lxml и всего, что тяжелее стандартной библиотеки.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..i18n import normalize_lang, tr

FB2 = "fb2"
EPUB = "epub"
AZW3 = "azw3"

DEFAULT_OUTPUT_FORMAT = FB2


@dataclass(frozen=True)
class OutputFormat:
    """Описание формата результата."""

    id: str
    label: str
    ext: str          # расширение с точкой, нижний регистр
    writable: bool    # умеем ли писать этот формат (для «Заменить» и выбора в интерфейсе)
    hint: str = ""    # короткая подсказка для интерфейса


_FORMATS: dict[str, OutputFormat] = {
    FB2: OutputFormat(FB2, "FB2", ".fb2", True, "родной формат приложения"),
    EPUB: OutputFormat(EPUB, "EPUB", ".epub", True, "для большинства читалок и приложений"),
    AZW3: OutputFormat(AZW3, "AZW3", ".azw3", True, "для Kindle"),
}

OUTPUT_FORMATS: tuple[str, ...] = (FB2, EPUB, AZW3)

# Формат результата, который можно записать вместо исходного файла («Заменить»).
# FB2.ZIP сюда не входит: его заменить нельзя, результат пишется рядом как .fb2.
_SOURCE_SUFFIX_FORMAT: dict[str, str] = {
    ".fb2": FB2,
    ".epub": EPUB,
    ".azw3": AZW3,
}


def normalize_output_format(value, default: str = DEFAULT_OUTPUT_FORMAT) -> str:
    """Приводит значение к идентификатору формата; мусор → ``default``."""
    s = str(value or "").strip().lower().lstrip(".")
    if s in _FORMATS:
        return s
    d = str(default or "").strip().lower()
    return d if d in _FORMATS else DEFAULT_OUTPUT_FORMAT


def get_output_format(fmt) -> OutputFormat:
    """Описание формата (мусор → формат по умолчанию)."""
    return _FORMATS[normalize_output_format(fmt)]


def output_ext(fmt) -> str:
    """Расширение с точкой для формата результата: ``epub`` → ``.epub``."""
    return get_output_format(fmt).ext


def output_label(fmt) -> str:
    """Подпись формата для интерфейса: ``epub`` → ``EPUB``."""
    return get_output_format(fmt).label


def output_format_hint(fmt, lang: str = "ru") -> str:
    """Локализованная короткая подсказка формата для интерфейса."""
    fid = normalize_output_format(fmt)
    if normalize_lang(lang) == "en":
        return tr(f"format.{fid}.hint", "en")
    return _FORMATS[fid].hint


def source_format_of(path: Path | str) -> str:
    """Формат файла по расширению, если это один из форматов результата; иначе пустая строка.

    ``книга.fb2.zip`` и прочие импортируемые форматы (txt, docx, …) возвращают ``""``:
    они не могут быть заменены результатом в том же расширении.
    """
    return _SOURCE_SUFFIX_FORMAT.get(Path(str(path)).suffix.lower(), "")


def format_from_output_path(path: Path | str | None, default: str = DEFAULT_OUTPUT_FORMAT) -> str:
    """Формат готового файла по его суффиксу (для старых записей библиотеки без поля формата)."""
    if not path:
        return normalize_output_format("", default)
    return normalize_output_format(_SOURCE_SUFFIX_FORMAT.get(Path(str(path)).suffix.lower(), ""), default)


def can_overwrite_source(source_path: Path | str, fmt) -> bool:
    """«Заменить» допустимо, только если расширение исходника совпадает с форматом результата."""
    fid = normalize_output_format(fmt)
    return bool(_FORMATS[fid].writable and source_format_of(source_path) == fid)


# Режим обработки книги: через рабочий FB2 или нативный EPUB → EPUB (правки прямо в архиве).
PIPELINE_FB2 = "fb2_pipeline"
PIPELINE_NATIVE_EPUB = "native_epub"


def normalize_pipeline_mode(value) -> str:
    """Мусор и пусто → ``fb2_pipeline`` (так читаются все прежние записи и чекпоинты)."""
    return PIPELINE_NATIVE_EPUB if str(value or "").strip().lower() == PIPELINE_NATIVE_EPUB else PIPELINE_FB2


def resolve_pipeline_mode(source_path: Path | str, output_format, *, native_enabled: bool = True,
                          forced: str = "") -> str:
    """Нативный режим: источник ``.epub`` и результат EPUB (если не отключён настройкой или книгой)."""
    if str(forced or "").strip().lower() == PIPELINE_FB2:
        return PIPELINE_FB2
    if Path(str(source_path)).suffix.lower() != ".epub" or normalize_output_format(output_format) != EPUB:
        return PIPELINE_FB2
    if native_enabled or str(forced or "").strip().lower() == PIPELINE_NATIVE_EPUB:
        return PIPELINE_NATIVE_EPUB
    return PIPELINE_FB2


def result_name(stem: str, fmt, *, suffix: str = "_fixed") -> str:
    """Имя файла результата: ``Название`` + ``_fixed`` + расширение формата."""
    return f"{stem}{suffix}{output_ext(fmt)}"
