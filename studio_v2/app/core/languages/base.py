# -*- coding: utf-8 -*-
"""Абстрактный языковой профиль (LanguageProfile) и фабрика выбора.

Текущая реализация одна — RussianLanguageProfile (ru.py): русская
типографика, pymorphy3-словарь и русские промпты. Реестр фабрики готов
к добавлению en.py / generic.py без изменения пайплайна: неизвестный
код языка сейчас откатывается к русскому профилю (прежнее поведение),
поскольку весь текущий пайплайн рассчитан на русскую корректуру.
"""

from __future__ import annotations

from typing import Callable
from . import common
from abc import ABC, abstractmethod


class LanguageProfile(ABC):
    """Правила одного языка: типографика, словарь, предфильтр, промпты."""

    PROOFREAD_ARBITER_JSON_SCHEMA: dict
    PROOFREAD_CATEGORIES: tuple[str, ...]
    PROOFREAD_JSON_SCHEMA: dict
    PROOFREAD_VERIFY_BATCH_JSON_SCHEMA: dict
    PROOFREAD_VERIFY_JSON_SCHEMA: dict
    apply_excluded_auto_terms: Callable
    classify_edit_confidence: Callable
    classify_typography_change: Callable
    filter_paragraph_edits: Callable
    find_offline_confident_edits: Callable
    group_for_edit: Callable
    normalize_excluded_terms = staticmethod(common.normalize_excluded_terms)
    normalize_term_key = staticmethod(common.normalize_term_key)
    verify_system_prompt: Callable[[], str]
    verify_batch_system_prompt: Callable[[], str]
    arbiter_system_prompt: Callable[[], str]
    filter_auto_names = staticmethod(common.filter_auto_names)

    code: str = ""
    name: str = ""

    @property
    @abstractmethod
    def prompt_language(self) -> str:
        """Код языка промптов ИИ (например, ``"ru"``)."""

    @abstractmethod
    def detect(self, text: str) -> str:
        """Определить код языка по фрагменту текста."""

    @abstractmethod
    def typography_rules(self, text: str) -> str:
        """Детерминированная типографика одной строки/абзаца."""

    @abstractmethod
    def is_suspicious_paragraph(
        self, text: str, *, rare_oov_words: set[str] | None = None
    ) -> bool:
        """Предфильтр: стоит ли отдавать абзац в ИИ-корректуру."""

    def vocab_terms(
        self, paragraphs: list[str], user_terms: list[str] | None = None
    ) -> tuple[set[str], list[str]]:
        """(защищённые словоформы, канонические термины) по текстам книги."""
        terms = [str(t) for t in (user_terms or []) if str(t).strip()]
        return {t.lower() for t in terms}, terms

    def rare_oov_words(self, paragraphs: list[str], protected_forms) -> set[str]:
        """Редкие слова вне словаря — кандидаты в ИИ-корректуру."""
        return set()

    def proofread_system_prompt(self) -> str:
        """Системный промпт корректуры на языке профиля."""
        return "You are a careful fiction proofreader. Answer with strict JSON only."


_LANGUAGE_REGISTRY: dict[str, type[LanguageProfile]] = {}


def register_language_profile(code: str, cls: type[LanguageProfile]) -> None:
    """Зарегистрировать профиль в фабрике (точка расширения EN/generic)."""
    _LANGUAGE_REGISTRY[str(code).strip().lower()] = cls


def _register_ru() -> None:
    if "ru" not in _LANGUAGE_REGISTRY:
        from .ru import RussianLanguageProfile

        register_language_profile("ru", RussianLanguageProfile)


def get_language_profile(code: str | None = None, *, text: str | None = None) -> LanguageProfile:
    """Выбрать профиль по коду языка книги или по фрагменту текста."""
    _register_ru()
    key = str(code or "").strip().lower()
    if not key and text:
        # Детект по русскому профилю; прочие языки пока не поддержаны.
        key = _LANGUAGE_REGISTRY["ru"]().detect(text)
    cls = _LANGUAGE_REGISTRY.get(key) or _LANGUAGE_REGISTRY["ru"]
    return cls()


def detect_language(text: str) -> str:
    """Код языка текста текущими средствами (русский профиль)."""
    return get_language_profile(text=text).detect(text)
