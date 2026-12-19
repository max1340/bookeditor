"""Conservative fallback and shared English review vocabulary."""
from __future__ import annotations

import re

from . import common
from .base import LanguageProfile, detect_language


class GenericLanguageProfile(LanguageProfile):
    code = "generic"
    name = "Generic"
    prompt_language = "en"
    allow_proofread = False
    detect = staticmethod(detect_language)
    PROOFREAD_CATEGORIES = ("punctuation", "spacing", "typo", "typography", "capitalization")
    punctuation_category, spacing_category, typo_category, typography_category = PROOFREAD_CATEGORIES[:4]
    PROOFREAD_JSON_SCHEMA = common.proofread_schema(PROOFREAD_CATEGORIES)
    PROOFREAD_ARBITER_JSON_SCHEMA = common.PROOFREAD_ARBITER_JSON_SCHEMA
    PROOFREAD_VERIFY_JSON_SCHEMA = common.PROOFREAD_VERIFY_JSON_SCHEMA
    PROOFREAD_VERIFY_BATCH_JSON_SCHEMA = common.PROOFREAD_VERIFY_BATCH_JSON_SCHEMA

    def typography_rules(self, text):
        if re.search(r"[<>{}`]|://|www\.|\w+@|^\s{2}", text):
            return text
        return re.sub(r"(?<=[^\d\s]) {2,}(?=[^\d\s])", " ", text)

    def is_suspicious_paragraph(self, text, *, rare_oov_words=None):
        return False

    def apply_excluded_auto_terms(self, forms, names, excluded, *, user_terms=None):
        return self.vocab_terms([], user_terms)

    def find_offline_confident_edits(self, paragraph, protected_forms):
        return []

    def filter_paragraph_edits(self, paragraph, raw_edits, protected_forms, morph=None):
        return [], [(edit, "Unsupported language") for edit in raw_edits]

    def classify_edit_confidence(self, paragraph, edit, **kwargs):
        return "review"

    def group_for_edit(self, category, reason, before="", after=""):
        return category, category.capitalize()

    def classify_typography_change(self, before, after):
        return "typography", "Typography", "Normalize typography"
