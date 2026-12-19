"""Book language detection and proofreading profile registry."""
from __future__ import annotations

from abc import ABC, abstractmethod
import re
from typing import Callable

from . import common


class LanguageProfile(ABC):
    """Правила одного языка: типографика, словарь, предфильтр, промпты."""

    PROOFREAD_ARBITER_JSON_SCHEMA: dict
    PROOFREAD_CATEGORIES: tuple[str, ...]
    punctuation_category: str
    spacing_category: str
    typo_category: str
    typography_category: str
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

    allow_proofread = True
    morph_factory = None
    join_hyphen = None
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

    def protected_text(self, text: str) -> bool:
        return False

    def edit_reason(self, reason: str, category: str) -> str:
        return reason

    batch_header = "Check numbered paragraphs only. Context is read-only:"
    context_label = "Context"
    dictionary_header = "Protected terms: "

    def context_part(self, text, *, before):
        return f"before={text}" if before else f"after={text}"

    def verify_user_prompt(self, paragraph, edit):
        import json
        return json.dumps({"paragraph": paragraph, "edit": edit}, ensure_ascii=False)

    def wrap_system_prompt(self) -> str:
        return ('Identify OCR line breaks within one sentence. Input: [id, tail, head]. '
                'Return only JSON {"merge":[ids]} for certain continuations. Never join dialogue.')

    def proofread_system_prompt(self) -> str:
        """Системный промпт корректуры на языке профиля."""
        return "You are a careful fiction proofreader. Answer with strict JSON only."


_LANGUAGE_REGISTRY: dict[str, type[LanguageProfile]] = {}


def register_language_profile(code: str, cls: type[LanguageProfile]) -> None:
    """Зарегистрировать профиль в фабрике (точка расширения EN/generic)."""
    _LANGUAGE_REGISTRY[str(code).strip().lower()] = cls


def get_language_profile(code: str | None = None, *, text: str | None = None) -> LanguageProfile:
    key = str(code or "").strip().lower().replace("_", "-").split("-")[0]
    if key in ("", "und", "auto"):
        key = detect_language(text or "")
    if key not in _LANGUAGE_REGISTRY:
        if key == "ru":
            from .ru import RussianLanguageProfile
            register_language_profile(key, RussianLanguageProfile)
        elif key == "en":
            from .en import EnglishLanguageProfile
            register_language_profile(key, EnglishLanguageProfile)
        else:
            from .generic import GenericLanguageProfile
            return GenericLanguageProfile()
    return _LANGUAGE_REGISTRY[key]()


def detect_language(text: str) -> str:
    """Use script dominance and frequent function words for unlabelled text."""
    sample = str(text or "")[:50000].casefold()
    cyr = sum("а" <= c <= "я" or c in "ёіїєґў" for c in sample)
    lat = sum("a" <= c <= "z" for c in sample)
    total = sum(c.isalpha() for c in sample)
    if not total:
        return "und"
    if cyr > total * .55:
        if "ў" in sample:
            return "be"
        if any(c in sample for c in "іїєґ"):
            return "uk"
        return "ru"
    if lat > total * .55:
        words = set(re.findall(r"[a-z]+", sample))
        if words.intersection("the this that these those and with was are is it he she my you his her they of from have had for not but book english hello world".split()):
            return "en"
    return "und"


def detect_body_language(root) -> str:
    """Sample body text only, excluding metadata and base64 images."""
    sample = []
    remaining = 50000
    for body in root.findall("./{*}body"):
        for text in body.itertext():
            sample.append(text[:remaining])
            remaining -= len(text)
            if remaining <= 0:
                break
        if remaining <= 0:
            break
    return detect_language(" ".join(sample))
