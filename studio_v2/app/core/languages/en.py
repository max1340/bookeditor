"""English prose. Reject uncertain word changes before asking the arbiter."""
from __future__ import annotations

import re
from collections import Counter
from functools import lru_cache

from .base import detect_language
from .common import levenshtein, filter_auto_names
from .generic import GenericLanguageProfile

_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")
_LITERAL = re.compile(
    r"https?://|www\.|\w+@\w+\.|<[/!?\w][^>]*>|`|\w+\s*(?:==?|!=|:=|\+=)|"
    r"[{}]|\w+\(['\"\w)]|^\s*(?:def |class |import |SELECT |//|#include )", re.I
)
_SUSPICIOUS = re.compile(
    r"\b([A-Za-z]+)\s+\1\b|\bi\b|[.!?]\s+[a-z]|[a-zA-Z][а-яА-ЯёЁ]|"
    r"[а-яА-ЯёЁ][a-zA-Z]|,\s*,|(?<!\.)\.\.(?!\.)|\s+[,;!?]|\b(?:alot|teh|cant|dont)\b"
)
_STOP = set("I The This That These Those And Or For A An But He She We They It You In On As At To Of By My His Her Mr Mrs Ms Dr".split())
_COMMON = set("the receive received world spelling address believe friend their there international interesting paragraph example information something different people beautiful because run city cat walk".split())
_BAD = set("teh recieve recieved wrld speling adress beleive freind alot".split())
_INFLECTION = re.compile(r"(?:ies|ing|ed|es|s|er|est)$")
_PROTECTED = re.compile(r"\d+(?:[.,:/-]\d+)*|[^\w\s.,;:!?…]|[_\r\n]")
_OFFLINE = re.compile(r"\balot\b|\b(the|an|a|of|to|in) +\1\b|, *,| +,(?!\d)")


@lru_cache(maxsize=1)
def _dictionary():
    try:
        from spellchecker import SpellChecker
        return SpellChecker(language="en").word_frequency
    except (ImportError, OSError, ValueError):
        return None


class EnglishMorph:
    @property
    def has_dictionary(self):
        return _dictionary() is not None

    def is_known(self, word):
        word = word.lower()
        dictionary = _dictionary()
        return word in _COMMON or (dictionary is not None and word in dictionary)

    def lemma(self, word):
        """Only accept a suffix analysis when its stem is attested."""
        word = word.lower()
        suffix = _INFLECTION.search(word)
        if suffix:
            stem = word[:suffix.start()]
            if suffix.group() == "ies" and self.is_known(stem + "y"):
                return stem + "y"
            if suffix.group() in {"ing", "ed"} and len(stem) > 2 and stem[-1] == stem[-2] and self.is_known(stem[:-1]):
                return stem[:-1]
            for candidate in (stem, stem + "e", word[:-1] if word.endswith("s") else ""):
                if len(candidate) >= 2 and self.is_known(candidate):
                    return candidate
        return word


_MORPH = EnglishMorph()


def join_hyphen(left_word, right_word):
    joined = left_word + right_word
    if (right_word[:1].islower() and _MORPH.is_known(joined)
            and left_word.lower() not in {"co", "ex", "non", "self", "re", "well", "pre"}
            and left_word.lower() not in {"mother", "father", "brother", "sister", "part", "long", "short"}):
        return joined
    return left_word + "-" + right_word


def fix_typography_text(text):
    if _LITERAL.search(text):
        return text
    text = re.sub(r"([A-Za-z]+)-\r?\n[ \t]*([a-z]+)", lambda m: join_hyphen(*m.groups()), text)
    text = re.sub(r"[ \t\u00a0\u202f]+", " ", text)
    text = re.sub(r" +([,.;:!?])", r"\1", text)
    text = re.sub(r"(?<!\.)\.\.\.(?!\.)", "…", text)
    text = re.sub(r"(?<=[^\s\d]) *(?:--|—| - ) *(?=[^\s\d])", "—", text)
    text = re.sub(r"(?<=[A-Za-z])'(?=\w)", "’", text)
    text = re.sub(r"(?<!\w)'(?=\S)", "‘", text)
    text = re.sub(r"(?<!\d)'", "’", text)
    text = re.sub(r'(?<!\w)"(?=\S)', "“", text)
    # A paired quotation can end in a number. Leave unpaired inch marks alone.
    text = re.sub(r'(“[^“”"\n]*\d)"', r"\1”", text)
    return re.sub(r'(?<!\d)"', "”", text)


def _forms(names):
    return {word.lower() for name in names for word in _WORD.findall(name) if word.lower() not in {"of", "the", "and"}}


def extract_book_proper_nouns(paragraphs, user_terms=None):
    lower = set()
    candidates = []
    for paragraph in paragraphs:
        previous = None
        for match in _WORD.finditer(paragraph):
            word = re.sub("['’]s$", "", match.group())
            if word.islower():
                lower.add(word)
            if not word.istitle() or word in _STOP:
                continue
            start = match.start()
            prefix = paragraph[max(0, start - 64):start].rstrip(" \t‘“\"'")
            if previous is not None and re.fullmatch(r"\s+(?:(?:of|the|and)\s+)*", paragraph[previous:start]):
                candidates[-1] += paragraph[previous:start] + word
            elif (prefix and prefix[-1] not in ".?!…" or re.search(r"\b(?:Mr|Mrs|Ms|Dr)\.$", prefix)
                  or match.group() != word or re.match(r"\s+of (?:the )?[A-Z]", paragraph[match.end():])):
                candidates.append(word)
            else:
                continue
            previous = match.end()
    names = list(dict.fromkeys([*(user_terms or []), *(n for n in candidates if not _forms([n]) & lower)]))
    return _forms(names), names


def validate_atomic_edit(paragraph, edit, protected_forms, morph=None):
    morph = morph or _MORPH
    if not isinstance(edit, dict) or edit.get("category") not in EnglishLanguageProfile.PROOFREAD_CATEGORIES:
        return False, "Unknown category"
    before, after = edit.get("before"), edit.get("after")
    if not isinstance(before, str) or not isinstance(after, str) or not before or before == after or paragraph.count(before) != 1:
        return False, "Missing or ambiguous span"
    result = paragraph.replace(before, after, 1)
    if abs(len(result) - len(paragraph)) * 20 > len(paragraph):
        return False, "Length changed by over 5%"
    if _LITERAL.search(paragraph) or _LITERAL.search(result):
        return False, "Protected code or link"
    if (_PROTECTED.findall(paragraph) != _PROTECTED.findall(result)
            or _PROTECTED.findall(_WORD.sub("_", paragraph)) != _PROTECTED.findall(_WORD.sub("_", result))):
        return False, "Protected numbers, quotes or dashes"
    dialogue = re.match(r"^\s*[—–-]\s*", paragraph)
    if dialogue and not result.startswith(dialogue.group()):
        return False, "Dialogue"
    old, new = _WORD.findall(paragraph), _WORD.findall(result)
    if len(old) != len(new):
        return False, "Word count"
    changes = [(a, b) for a, b in zip(old, new) if a != b]
    if changes and _WORD.sub("_", paragraph) != _WORD.sub("_", result):
        return False, "Do not combine a word edit with punctuation or spacing"
    if changes == [("i", "I")] and edit["category"] == "capitalization" and "i" not in protected_forms:
        return True, ""
    if not changes and edit["category"] in {"typo", "capitalization"}:
        return False, "Category mismatch"
    if edit["category"] == "spacing" and "".join(paragraph.split()) != "".join(result.split()):
        return False, "Spacing cannot change punctuation"
    if changes:
        if len(changes) != 1 or edit["category"] != "typo":
            return False, "Only one typo"
        a, b = changes[0]
        if not (a.isascii() and b.isascii() and a.islower() and b.islower()) or {a, b} & protected_forms:
            return False, "Protected name"
        if (max(len(a), len(b)) > 48 or levenshtein(a, b) > 2 or morph.is_known(a)
                or (not morph.has_dictionary and a not in _BAD)
                or morph.lemma(a) == morph.lemma(b) or not morph.is_known(b)):
            return False, "Word substitution or inflection"
    return True, ""


def filter_paragraph_edits(paragraph, raw_edits, protected_forms, morph=None):
    accepted, rejected, occupied = [], [], []
    current = paragraph
    for edit in raw_edits:
        if len(raw_edits) > 5:
            rejected.append((edit, "Too many changes"))
            continue
        valid, reason = validate_atomic_edit(paragraph, edit, protected_forms, morph)
        if valid:
            start = paragraph.index(edit["before"])
            end = start + len(edit["before"])
            proposed = current.replace(edit["before"], edit["after"], 1)
            if (any(start < b and end > a for a, b in occupied) or current.count(edit["before"]) != 1
                    or abs(len(proposed) - len(paragraph)) * 20 > len(paragraph)):
                reason = "Overlapping or excessive edits"
            else:
                occupied.append((start, end))
                accepted.append(dict(edit))
                current = proposed
                continue
        rejected.append((edit, reason))
    return accepted, rejected


def find_offline_confident_edits(paragraph, protected_forms):
    if _LITERAL.search(paragraph):
        return []
    edits = []
    for match in _OFFLINE.finditer(paragraph):
        before = match.group()
        if paragraph.count(before) != 1 or _forms([before]) & protected_forms:
            continue
        if before == "alot":
            after, reason = "a lot", "Separate words"
        elif match[1]:
            after, reason = match[1], "Duplicate word"
        else:
            after, reason = ",", "Comma spacing"
        edits.append(dict(before=before, after=after, category="spacing", reason=reason))
    return edits


class EnglishLanguageProfile(GenericLanguageProfile):
    code = "en"
    name = "English"
    allow_proofread = True
    prompt_language = "en"
    detect = staticmethod(detect_language)
    morph_factory = EnglishMorph
    join_hyphen = staticmethod(join_hyphen)
    typography_rules = staticmethod(fix_typography_text)
    vocab_terms = staticmethod(extract_book_proper_nouns)
    filter_paragraph_edits = staticmethod(filter_paragraph_edits)
    find_offline_confident_edits = staticmethod(find_offline_confident_edits)

    def apply_excluded_auto_terms(self, protected_forms, canonical_names, excluded_terms, *, user_terms=None):
        kept = filter_auto_names(canonical_names, excluded_terms, user_terms=user_terms)
        return (set(protected_forms) - _forms(excluded_terms or [])) | _forms(kept), kept

    def rare_oov_words(self, paragraphs, protected_forms):
        counts = Counter(w for p in paragraphs for w in _WORD.findall(p)
                         if w.isascii() and w.isalpha() and w.islower() and 3 <= len(w) <= 40)
        return {w for w, n in counts.items() if n <= 2 and w not in protected_forms
                and (w in _BAD or (_MORPH.has_dictionary and not _MORPH.is_known(w)))}

    def is_suspicious_paragraph(self, text, *, rare_oov_words=None):
        return not _LITERAL.search(text) and (bool(_SUSPICIOUS.search(text))
            or bool(rare_oov_words and rare_oov_words.intersection(_WORD.findall(text))))

    def classify_edit_confidence(self, paragraph, edit, *, protected_forms=None):
        if edit.get("confidence") == "high" and (
            edit["category"] == "spacing" or
            (edit["category"] == "typo" and (_MORPH.has_dictionary or edit["before"] in _BAD))
        ):
            return "confident"
        return "review"

    def protected_text(self, text):
        return bool(_LITERAL.search(text))

    def edit_reason(self, reason, category):
        if not reason or re.search("[а-яА-ЯёЁ]", reason):
            return category.capitalize()
        return " ".join(reason.split()[:6])

    def proofread_system_prompt(self):
        return (
            "Proofread English fiction conservatively. Input lines are paragraph_id|text. "
            "Correct only unmistakable punctuation, spacing, typo, typography or capitalization errors. "
            "Never rewrite or change meaning, word order, inflection, names, numbers, dialogue, quotes or code. "
            "Use a unique short verbatim before span and its minimal replacement. "
            "Return strict JSON only: edits is an array of objects with paragraph_id (integer), "
            "before, after, category, reason (2-4 English words), confidence (high, medium or low). "
            "When unsure return an empty edits array."
        )

    def verify_system_prompt(self):
        return (
            "Allow only an indisputable English correction preserving meaning, grammar, style, "
            "names, numbers and dialogue. Return JSON with boolean allow and a brief English reason."
        )

    def verify_batch_system_prompt(self):
        return self.verify_system_prompt() + " Return a results array with id, allow and reason for each edit."

    def arbiter_system_prompt(self):
        return (
            "Judge English fiction edits. Accept only clear errors, reject rewrites or changes to "
            "inflection, names, numbers or dialogue. Mark uncertain edits for review. Return strict "
            "JSON with a results array of id, decision (accept, reject or review) and short English reason."
        )
