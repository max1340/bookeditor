# -*- coding: utf-8 -*-
"""Абстрактный контракт документа книги (BookDocument).

Пайплайн, чекпоинты и UI зависят только от этого интерфейса, поэтому
нативный EPUB позже добавится новым модулем без переписывания ядра.
Сейчас единственная реализация — FB2Document; импортируемые форматы
по-прежнему конвертируются в FB2 при загрузке, как и раньше.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


@dataclass
class ParagraphInfo:
    """Абзац книги для пайплайна: порядковый индекс, текст и глава."""

    index: int
    text: str
    chapter: str = ""


@dataclass
class ValidationResult:
    """Итог валидации документа (для FB2 — XSD FictionBook)."""

    ok: bool
    errors: tuple[str, ...] = ()
    fixed: bool = False


class BookDocument(ABC):
    """Интерфейс книги любого формата."""

    format_id: str = ""

    @classmethod
    @abstractmethod
    def load(cls, path: Path | str) -> "BookDocument":
        """Загрузить книгу с диска."""

    @abstractmethod
    def iter_paragraphs(self) -> list[ParagraphInfo]:
        """Редактируемые абзацы в порядке книги."""

    @abstractmethod
    def apply_edits(self, edits: Iterable[Any]) -> int:
        """Применить правки (dict или core.schemas.EditItem); вернуть число применённых."""

    @abstractmethod
    def validate(self) -> ValidationResult:
        """Проверить документ по схеме формата."""

    @abstractmethod
    def save(self, target: Path | str) -> Any:
        """Записать итоговый файл; вернуть результат сохранения формата."""

    @abstractmethod
    def metadata(self) -> dict[str, str]:
        """Метаданные: title, first_name, last_name, annotation, lang."""


def get_document_format(path: Path | str):
    """Фабрика формата по расширению файла.

    Реестр расширяется новыми форматами здесь; пока все поддерживаемые
    расширения обслуживаются FB2Document (конвертация в FB2 при загрузке).
    """
    from .fb2 import FB2Document

    return FB2Document


def load_document(path: Path | str) -> BookDocument:
    """Загрузить книгу через фабрику формата."""
    return get_document_format(path).load(path)
