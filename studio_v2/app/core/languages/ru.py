# -*- coding: utf-8 -*-
"""Программный слой валидации, морфологии и разбора ответов ИИ-корректора."""

from __future__ import annotations

import ast
import difflib
import json
import re
import threading
from collections import Counter
from functools import lru_cache
from typing import Any

try:
    import pymorphy3  # type: ignore
except ImportError:
    pymorphy3 = None

PROOFREAD_CATEGORIES = (
    "пунктуация",
    "слитно-раздельно",
    "опечатка",
    "типографика",
)

PROOFREAD_CONFIDENCE_LEVELS = (
    "high",
    "medium",
    "low",
)

ARBITER_DECISIONS = (
    "accept",
    "reject",
    "review",
)

PROOFREAD_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "paragraph_id": {"type": "integer"},
                    "before": {"type": "string"},
                    "after": {"type": "string"},
                    "category": {
                        "type": "string",
                        "enum": list(PROOFREAD_CATEGORIES),
                    },
                    "reason": {"type": "string"},
                    "confidence": {
                        "type": "string",
                        "enum": list(PROOFREAD_CONFIDENCE_LEVELS),
                    },
                },
                "required": ["paragraph_id", "before", "after", "category", "reason", "confidence"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["edits"],
    "additionalProperties": False,
}

PROOFREAD_ARBITER_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "decision": {
                        "type": "string",
                        "enum": list(ARBITER_DECISIONS),
                    },
                    "reason": {"type": "string"},
                },
                "required": ["id", "decision", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["results"],
    "additionalProperties": False,
}

PROOFREAD_VERIFY_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "allow": {"type": "boolean"},
        "reason": {"type": "string"},
    },
    "required": ["allow", "reason"],
    "additionalProperties": False,
}

PROOFREAD_VERIFY_BATCH_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "allow": {"type": "boolean"},
                    "reason": {"type": "string"},
                },
                "required": ["id", "allow", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["results"],
    "additionalProperties": False,
}

_THINK_BLOCK_RE = re.compile(
    r"(?:<think>.*?</think>|<\|\s*thought\s*\|>.*?(?:</\|\s*thought\s*\|>|<\|\s*end_of_thought\s*\|>)|<thought>.*?</thought>)",
    re.IGNORECASE | re.DOTALL,
)
_UNCLOSED_THINK_RE = re.compile(
    r"(?:<think>|<\|\s*thought\s*\|>|<thought>).*$",
    re.IGNORECASE | re.DOTALL,
)
_CODE_FENCE_START_RE = re.compile(r"^\s*```(?:json)?\s*", re.IGNORECASE)
_CODE_FENCE_END_RE = re.compile(r"\s*```\s*$")
_TRAILING_COMMA_RE = re.compile(r",(\s*[}\]])")


def _strip_think_and_fences(raw: str) -> str:
    txt = str(raw or "").strip()
    txt = _THINK_BLOCK_RE.sub("", txt).strip()
    m_open = _UNCLOSED_THINK_RE.search(txt)
    if m_open:
        tail = txt[m_open.start():]
        # Если модель не закрыла <think>, но после него на новой строке всё же выдала JSON-объект — спасаем JSON.
        json_m = re.search(r'(?:\n|\r)\s*(\{(?:\s*"(?:edits|results|allow|heading_indices|pairs)"|\s*\}))', tail)
        if json_m:
            txt = (txt[:m_open.start()] + tail[json_m.start(1):]).strip()
        else:
            txt = _UNCLOSED_THINK_RE.sub("", txt).strip()
    txt = _CODE_FENCE_START_RE.sub("", txt)
    txt = _CODE_FENCE_END_RE.sub("", txt)
    return txt.strip()


def _extract_outer_json(text: str) -> str:
    start = text.find("{")
    if start < 0:
        return text
    depth = 0
    in_str = False
    esc = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if esc:
            esc = False
            continue
        if ch == "\\" and in_str:
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if not in_str:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[start : idx + 1]
    return text[start:]


def _escape_raw_newlines_in_strings(text: str) -> str:
    out: list[str] = []
    in_str = False
    esc = False
    for ch in text:
        if esc:
            out.append(ch)
            esc = False
            continue
        if ch == "\\" and in_str:
            out.append(ch)
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            out.append(ch)
            continue
        if in_str and ch in ("\n", "\r"):
            out.append("\\n" if ch == "\n" else "")
            continue
        out.append(ch)
    return "".join(out)


def _close_truncated_json(text: str) -> str:
    stack: list[str] = []
    in_str = False
    esc = False
    for ch in text:
        if esc:
            esc = False
            continue
        if ch == "\\" and in_str:
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if not in_str:
            if ch in "{[":
                stack.append("}" if ch == "{" else "]")
            elif ch in "}]" and stack:
                if (ch == "}" and stack[-1] == "}") or (ch == "]" and stack[-1] == "]"):
                    stack.pop()
    res = text.rstrip().rstrip(",")
    if in_str:
        res += '"'
    if stack:
        res += "".join(reversed(stack))
    return res


def _try_loads_dict(candidate: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    return None


def repair_and_parse_json(text: str) -> dict[str, Any]:
    """Устойчивый парсер ответов ИИ с автопочинкой типичных сбоев JSON."""
    cleaned = _strip_think_and_fences(text)
    if not cleaned:
        raise json.JSONDecodeError("Пустой ответ от ИИ", "", 0)

    res = _try_loads_dict(cleaned)
    if res is not None:
        return res

    extracted = _extract_outer_json(cleaned)
    variants = [
        extracted,
        _TRAILING_COMMA_RE.sub(r"\1", extracted),
        _TRAILING_COMMA_RE.sub(r"\1", _escape_raw_newlines_in_strings(extracted)),
        _close_truncated_json(_TRAILING_COMMA_RE.sub(r"\1", _escape_raw_newlines_in_strings(extracted))),
    ]
    for cand in variants:
        res = _try_loads_dict(cand)
        if res is not None:
            return res

    # Fallback для Python-подобных словарей с одинарными кавычками
    if "'" in extracted and "{" in extracted:
        py_cand = extracted.replace(": true", ": True").replace(": false", ": False").replace(": null", ": None")
        try:
            lit = ast.literal_eval(py_cand)
            if isinstance(lit, dict):
                return lit
        except Exception:
            pass

    parsed_final = json.loads(cleaned)
    if not isinstance(parsed_final, dict):
        raise ValueError("Ответ ИИ не является JSON-объектом")
    return parsed_final


_RE_BIN_EXTRACT = re.compile(r"Извлечено\s+<binary>.*?:\s*(\d+)", re.IGNORECASE)
_RE_BIN_RESTORE = re.compile(r"<binary>\s+возвращены.*?:\s*(\d+)", re.IGNORECASE)
_RE_SEC_HEADINGS = re.compile(r"ИИ-заголовки\s+оформлены\s+как\s+<section>:\s*(\d+)", re.IGNORECASE)
_RE_RAW_JSON_ERR = re.compile(r"^невалидный JSON:.*?(?:\(попытка\s+(\d+)\))?$", re.IGNORECASE | re.DOTALL)


def humanize_log_message(level: str, msg: str, detail: str = "") -> tuple[str, str]:
    """Возвращает (человеческое_сообщение, техническая_деталь) для журнала интерфейса."""
    raw = str(msg or "").strip()
    tech = str(detail or "").strip()

    m = _RE_BIN_EXTRACT.search(raw)
    if m:
        return f"Подготовлены иллюстрации и обложка ({m.group(1)}).", tech or raw

    m = _RE_BIN_RESTORE.search(raw)
    if m:
        return f"Иллюстрации и обложка сохранены без изменений ({m.group(1)}).", tech or raw

    m = _RE_SEC_HEADINGS.search(raw)
    if m:
        return f"Найдено и оформлено заголовков глав: {m.group(1)}.", tech or raw

    if raw.startswith("Битая ссылка ") and "<" not in raw:
        return raw, tech

    m = _RE_RAW_JSON_ERR.match(raw)
    if m:
        att = m.group(1) or "1"
        return f"ИИ ответил некорректно, повторяю запрос ({att} из 3).", tech or raw

    if "режиме lxml" in raw.lower() or "режим lxml" in raw.lower():
        clean = re.sub(r"\b(?:только\s+)?режим[е]?\s+lxml\b", "базовая обработка без ИИ", raw, flags=re.I)
        clean = re.sub(r"\s*\([^)]{40,}\)", "", clean).strip()
        return clean, tech or raw

    if "<" in raw and ">" in raw:
        no_tags = re.sub(r"</?(?:binary|section|title-info|book-title|title|body|p|br/?|a|note)\b[^>]*>", "", raw, flags=re.I)
        no_tags = re.sub(r"\s{2,}", " ", no_tags).strip(" .:—-")
        if no_tags:
            return no_tags, tech or raw

    return raw, tech


# ---------------------------------------------------------------------------
# Морфология, словарь имён книги и программный guard-фильтр (Этап 2)
# ---------------------------------------------------------------------------

_WORD_RE = re.compile(r"[А-Яа-яЁёA-Za-z0-9]+(?:-[А-Яа-яЁёA-Za-z0-9]+)*")
_DIGIT_TOKEN_RE = re.compile(r"\d+")
_QUOTE_CHARS = set('«»"„“”\'')
_CAP_WORD_RE = re.compile(r"\b([А-ЯЁA-Z][а-яёa-zА-ЯЁA-Z-]{1,35})\b")
_SENTENCE_END_CHARS = set(".!?…\n")

_RU_SUFFIXES = (
    "", "а", "я", "у", "ю", "о", "е", "ы", "и",
    "ой", "ей", "ом", "ем", "ов", "ев", "ам", "ям", "ах", "ях",
    "ами", "ями", "ого", "его", "ому", "ему", "ым", "им",
    "ых", "их", "ый", "ий", "ая", "яя", "ое", "ее", "ую", "юю",
    "ть", "л", "ла", "ло", "ли", "ет", "ут", "ют", "ит", "ат", "ят",
    "ем", "ишь", "ешь", "ите", "ете",
)

# Граммемы pymorphy3, обозначающие имена собственные
_PROPER_GRAMMEMES: frozenset[str] = frozenset({"Name", "Surn", "Patr", "Geox", "Orgn"})

# Падежные окончания для группировки вымышленных/иностранных имён вне словаря
_RU_CASE_ENDINGS: frozenset[str] = frozenset({
    "", "а", "я", "у", "ю", "ом", "ем", "ой", "ей", "е", "и", "ы",
    "ов", "ев", "ам", "ям", "ами", "ями", "ах", "ях", "ь", "й",
})

# Связка между двумя именами в конструкции «Имя и Имя» / «Имя Имя»
_NAME_COMBO_GAP_RE = re.compile(r"^[\s-]*(?:[а-яё]{1,3}[\s-]+)?[\s-]*$", re.IGNORECASE)


def levenshtein(a: str, b: str) -> int:
    """Расстояние Левенштейна между двумя строками."""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        cur = [i]
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            cur.append(min(cur[-1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = cur
    return prev[-1]


def damerau_levenshtein(a: str, b: str) -> int:
    """Оптимальное расстояние Дамерау-Левенштейна (с учётом перестановок соседних символов)."""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if not la:
        return lb
    if not lb:
        return la
    d = [[0] * (lb + 1) for _ in range(la + 1)]
    for i in range(la + 1):
        d[i][0] = i
    for j in range(lb + 1):
        d[0][j] = j
    for i in range(1, la + 1):
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            best = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                best = min(best, d[i - 2][j - 2] + cost)
            d[i][j] = best
    return d[la][lb]


def _norm_yo(s: str) -> str:
    return s.lower().replace("ё", "е")


def _common_prefix_len(a: str, b: str) -> int:
    lim = min(len(a), len(b))
    i = 0
    while i < lim and a[i] == b[i]:
        i += 1
    return i


def _heuristic_same_lemma(w1: str, w2: str) -> bool:
    s1, s2 = _norm_yo(w1), _norm_yo(w2)
    if not s1 or not s2 or s1 == s2:
        return False
    pref = _common_prefix_len(s1, s2)
    if pref < 3:
        return False
    tail1 = s1[pref:]
    tail2 = s2[pref:]
    # Если различаются только типичные флексии падежа/числа/рода при общем корне >= 4 или >= 70% длины слова
    if tail1 in _RU_SUFFIXES and tail2 in _RU_SUFFIXES:
        if pref >= 4 or pref >= 0.68 * max(len(s1), len(s2)):
            return True
    return False


class RussianMorph:
    """Потокобезопасная обёртка над pymorphy3 с фоллбэком на суффиксные эвристики."""

    _shared_lock = threading.Lock()
    _shared_analyzer = None
    _init_attempted = False

    def __init__(self, *, use_pymorphy: bool = True):
        self._use_pymorphy = use_pymorphy
        self._analyzer = self._get_analyzer() if use_pymorphy else None

    @classmethod
    def _get_analyzer(cls):
        if cls._init_attempted:
            return cls._shared_analyzer
        with cls._shared_lock:
            if cls._init_attempted:
                return cls._shared_analyzer
            cls._init_attempted = True
            if pymorphy3 is not None:
                try:
                    cls._shared_analyzer = pymorphy3.MorphAnalyzer()
                except Exception:
                    cls._shared_analyzer = None
            return cls._shared_analyzer

    @property
    def has_dictionary(self) -> bool:
        return self._analyzer is not None

    def parse(self, word: str) -> list[Any]:
        """Безопасная обёртка над анализатором: список разборов или []."""
        clean = str(word or "").strip().lower()
        if not clean or self._analyzer is None:
            return []
        try:
            return list(self._analyzer.parse(clean))
        except Exception:
            return []

    @lru_cache(maxsize=8192)
    def is_known(self, word: str) -> bool:
        clean = str(word or "").strip().lower()
        if not clean:
            return False
        if re.search(r"[А-Яа-яЁё]", clean) is None:
            return False
        if self._analyzer is None:
            return False
        try:
            return any(getattr(p, "is_known", False) for p in self.parse(clean))
        except Exception:
            return False

    @lru_cache(maxsize=8192)
    def pos_tags(self, word: str) -> frozenset[str]:
        clean = str(word or "").strip().lower()
        if not clean or self._analyzer is None:
            return frozenset()
        try:
            return frozenset(
                str(p.tag.POS)
                for p in self._analyzer.parse(clean)
                if getattr(p.tag, "POS", None)
            )
        except Exception:
            return frozenset()

    @lru_cache(maxsize=8192)
    def normal_forms(self, word: str) -> frozenset[str]:
        clean = str(word or "").strip().lower()
        if not clean:
            return frozenset()
        if self._analyzer is not None:
            try:
                return frozenset(_norm_yo(p.normal_form) for p in self._analyzer.parse(clean) if p.normal_form)
            except Exception:
                pass
        return frozenset([_norm_yo(clean)])

    @lru_cache(maxsize=4096)
    def all_forms_of(self, word: str) -> frozenset[str]:
        clean = str(word or "").strip().lower()
        if not clean:
            return frozenset()
        forms: set[str] = {clean, _norm_yo(clean)}
        if self._analyzer is not None:
            try:
                parses = self._analyzer.parse(clean)
                for p in parses[:3]:
                    forms.add(_norm_yo(p.normal_form))
                    for lx in p.lexeme:
                        forms.add(_norm_yo(lx.word))
            except Exception:
                pass
        # Эвристическое дополнение для редких/авторских имён вроде «Велес»
        stem = _norm_yo(clean)
        if len(stem) >= 4:
            for suf in ("", "а", "у", "ом", "е", "ы", "и", "я", "ю", "ем", "ой", "ей"):
                if len(stem) >= 5 and stem[-1] in "аяоеиыуе":
                    forms.add(stem[:-1] + suf)
                forms.add(stem + suf)
        return frozenset(forms)

    @lru_cache(maxsize=8192)
    def known_proper_lemma(self, word: str) -> str | None:
        """Нормальная форма слова, если pymorphy3 знает его как имя собственное."""
        clean = str(word or "").strip().lower()
        if not clean or self._analyzer is None:
            return None
        try:
            for p in self._analyzer.parse(clean):
                if not getattr(p, "is_known", False):
                    continue
                if set(getattr(p.tag, "grammemes", ())) & _PROPER_GRAMMEMES:
                    return str(p.normal_form or "")
        except Exception:
            pass
        return None

    @lru_cache(maxsize=8192)
    def known_lemma(self, word: str) -> str | None:
        """Нормальная форма по первому реальному (словарному) разбору pymorphy3."""
        clean = str(word or "").strip().lower()
        if not clean or self._analyzer is None:
            return None
        try:
            for p in self._analyzer.parse(clean):
                if getattr(p, "is_known", False) and p.normal_form:
                    return str(p.normal_form)
        except Exception:
            pass
        return None

    def same_lemma_diff_form(self, w1: str, w2: str) -> bool:
        """True, если w1 и w2 — разные грамматические формы одного слова (не ё/е)."""
        n1, n2 = _norm_yo(w1), _norm_yo(w2)
        if not n1 or not n2 or n1 == n2:
            return False
        if self._analyzer is not None:
            try:
                nf1 = self.normal_forms(w1)
                nf2 = self.normal_forms(w2)
                if nf1 & nf2:
                    return True
                if n2 in self.all_forms_of(w1) or n1 in self.all_forms_of(w2):
                    return True
            except Exception:
                pass
        return _heuristic_same_lemma(w1, w2)


_DEFAULT_MORPH = RussianMorph()


_PROPER_NOUN_STOPWORDS: frozenset[str] = frozenset({
    "он", "она", "оно", "они", "я", "ты", "мы", "вы",
    "не", "ни", "но", "да", "нет", "что", "как", "так", "ну", "это", "все",
    "только", "вот", "его", "ее", "их", "там", "тут", "уже", "еще",
    "если", "или", "же", "бы", "ли", "даже", "здесь", "потом", "когда",
    "тогда", "чтобы", "после", "перед", "через", "про", "при", "без", "под",
    "над", "для", "из", "от", "до", "за", "на", "по", "со", "во", "об", "ко",
    "ага", "ладно", "хорошо", "конечно", "может", "просто", "вообще", "сейчас",
    "теперь", "вдруг", "снова", "опять", "ведь", "пусть", "хотя", "пока",
    "где", "куда", "откуда", "почему", "зачем", "кто", "какой", "какая",
    "какое", "какие", "мой", "моя", "мое", "мои", "твой", "наш", "ваш", "свой",
    "этот", "эта", "эти", "тот", "та", "те", "такой", "сам", "сама", "сами",
    "само", "весь", "вся", "надо", "нельзя", "то", "лишь", "разве", "неужели",
    "однако", "кстати", "впрочем", "наверное", "значит", "потому", "поэтому",
    "итак", "этого", "этой", "этих", "тому", "того", "всем", "всего", "всех",
    "чем", "чему", "кем", "кого", "кому", "чего", "сколько", "столько",
})

_NON_PROPER_POS: frozenset[str] = frozenset({
    "NPRO", "CONJ", "PRCL", "PREP", "INTJ", "ADVB", "PRED",
})


def _is_mid_sentence_cap(paragraph: str, start_idx: int) -> bool:
    """True, если позиция заглавной буквы внутри предложения, а не в его начале."""
    if start_idx <= 0:
        return False
    left = paragraph[:start_idx]
    i = len(left) - 1
    while i >= 0 and left[i].isspace():
        i -= 1
    if i < 0:
        return False
    ch = left[i]
    # Пропускаем открывающие кавычки/скобки прямо перед словом
    if ch in '«"„(“(':
        j = i - 1
        while j >= 0 and left[j].isspace():
            j -= 1
        if j < 0:
            return False
        ch = left[j]
        i = j
    if ch in _SENTENCE_END_CHARS:
        return False
    if ch in ("—", "–", "-"):
        # Диалоговое тире в начале абзаца / после конца предложения / запятой / двоеточия
        k = i - 1
        while k >= 0 and left[k].isspace():
            k -= 1
        if k < 0 or left[k] in _SENTENCE_END_CHARS or left[k] in (",", ":"):
            return False
    if ch == ":" and left[max(0, i - 1) : i + 1]:
        # Прямая речь после «сказал: ...» / «сказал: «...» — начало высказывания
        if i + 1 < len(left):
            return False
    return True


def _expand_protected_token(word: str, morph: RussianMorph) -> set[str]:
    low = word.strip().lower()
    forms = set(morph.all_forms_of(low))
    forms.add(low)
    forms.add(_norm_yo(low))
    return forms


def _same_declension_form(a: str, b: str) -> bool:
    """True, если две словоформы похожи на склонения одного имени (общая основа + окончание)."""
    if not a or not b or a == b:
        return False
    if abs(len(a) - len(b)) > 3:
        return False
    pref = _common_prefix_len(a, b)
    if pref < 3:
        return False
    tail_a = a[pref:]
    tail_b = b[pref:]
    if tail_a not in _RU_CASE_ENDINGS or tail_b not in _RU_CASE_ENDINGS:
        return False
    # Короткая основа (3 буквы) допустима только если одна из форм — именительная (без окончания)
    if pref == 3 and tail_a and tail_b:
        return False
    return True


def _nominative_rank(low: str) -> int:
    """Условный ранг «именительности» окончания: меньше — вероятнее именительный падеж."""
    if not low:
        return 3
    if low.endswith(("й", "ь")) or low[-1] not in "аяоеиыуею":
        return 0  # нулевое окончание / -й / -ь
    if low.endswith(("а", "я", "о", "е")):
        return 1
    return 2  # -у / -ю / -ы / -и


def _heuristic_surface_score(item: tuple[str, int]) -> tuple[int, int, int, str]:
    """Ключ выбора канонической формы: короче, ближе к именительному падежу, чаще."""
    s, cnt = item
    low = _norm_yo(s.lower())
    return (len(low), _nominative_rank(low), -cnt, low)


def _group_canonical_display(group: dict[str, Any]) -> str:
    """Каноническая форма имени (именительный падеж, ед. ч.) для группы словоформ."""
    surfaces: Counter[str] = group["surfaces"]
    if group["proper"] and group["raw_lemmas"]:
        raw_lemma = max(group["raw_lemmas"].items(), key=lambda kv: (kv[1], kv[0]))[0]
        lemma_norm = _norm_yo(str(raw_lemma).lower())
        matching = [s for s in surfaces if _norm_yo(s.lower()) == lemma_norm]
        if matching:
            return max(matching, key=lambda s: (surfaces[s], s))
        raw_lemma = str(raw_lemma)
        return raw_lemma[:1].upper() + raw_lemma[1:]
    return min(surfaces.items(), key=_heuristic_surface_score)[0]


def _group_hits_lowercase(
    group: dict[str, Any],
    lowercase_forms: set[str],
    morph: RussianMorph,
) -> bool:
    """True, если словарно-нарицательная группа встречается в книге в нижнем регистре."""
    if not lowercase_forms:
        return False
    probe: set[str] = set()
    lemma_name = str(group.get("lemma_name") or "")
    if lemma_name:
        probe.add(_norm_yo(lemma_name.lower()))
    for surf in group["surfaces"]:
        ns = _norm_yo(surf.lower())
        probe.add(ns)
        if morph.has_dictionary:
            probe.update(morph.all_forms_of(ns))
    probe.discard("")
    return bool(probe & lowercase_forms)


def extract_book_proper_nouns(
    paragraphs: list[str],
    user_terms: list[str] | None = None,
    morph: RussianMorph | None = None,
) -> tuple[set[str], list[str]]:
    """Строит (набор_защищённых_словоформ, список_канонических_имён) по книге и пользовательскому словарю."""
    m = morph or _DEFAULT_MORPH
    records: list[dict[str, Any]] = []
    lowercase_forms: set[str] = set()
    unknown_norms: set[str] = set()

    for p in paragraphs or []:
        if not p:
            continue
        # Нижний регистр — доказательство нарицательности словарного слова
        for wm in _WORD_RE.finditer(p):
            wtok = wm.group(0)
            if wtok and wtok[0].islower():
                lowercase_forms.add(_norm_yo(wtok.lower()))

        cap_matches = list(_CAP_WORD_RE.finditer(p))
        if not cap_matches:
            continue
        mid_flags = [_is_mid_sentence_cap(p, cm.start(1)) for cm in cap_matches]
        combo_flags = [False] * len(cap_matches)
        for idx, cm in enumerate(cap_matches):
            if mid_flags[idx]:
                continue
            tok_low = cm.group(1).lower()
            if tok_low in _PROPER_NOUN_STOPWORDS or _norm_yo(tok_low) in _PROPER_NOUN_STOPWORDS:
                continue
            for nb in (idx - 1, idx + 1):
                if nb < 0 or nb >= len(cap_matches) or not mid_flags[nb]:
                    continue
                nb_low = cap_matches[nb].group(1).lower()
                if nb_low in _PROPER_NOUN_STOPWORDS or _norm_yo(nb_low) in _PROPER_NOUN_STOPWORDS:
                    continue
                if nb < idx:
                    gap = p[cap_matches[nb].end(1): cm.start(1)]
                else:
                    gap = p[cm.end(1): cap_matches[nb].start(1)]
                if _NAME_COMBO_GAP_RE.fullmatch(gap):
                    combo_flags[idx] = True
                    break

        for idx, cm in enumerate(cap_matches):
            tok = cm.group(1)
            if len(tok) < 2 or tok.isdigit():
                continue
            low = tok.lower()
            norm_low = _norm_yo(low)
            if norm_low in _PROPER_NOUN_STOPWORDS or low in _PROPER_NOUN_STOPWORDS:
                continue
            if m.has_dictionary:
                pos_set = m.pos_tags(low)
                if pos_set and pos_set.issubset(_NON_PROPER_POS):
                    continue

            proper_lemma = m.known_proper_lemma(low) if m.has_dictionary else None
            common_lemma = None
            if proper_lemma is None and m.has_dictionary and m.is_known(low):
                common_lemma = m.known_lemma(low)
            if proper_lemma:
                rec_kind = "proper"
                lemma_raw = proper_lemma
                rec_key: str | None = "lemma:" + _norm_yo(proper_lemma)
            elif common_lemma:
                rec_kind = "common"
                lemma_raw = common_lemma
                rec_key = "lemma:" + _norm_yo(common_lemma)
            else:
                rec_kind = "unknown"
                lemma_raw = None
                rec_key = None
                unknown_norms.add(norm_low)

            records.append({
                "surface": tok,
                "norm": norm_low,
                "key": rec_key,
                "kind": rec_kind,
                "lemma_raw": lemma_raw,
                "mid": bool(mid_flags[idx]),
                "combo": bool(combo_flags[idx]) and not bool(mid_flags[idx]),
            })

    # Неизвестные словарю формы объединяем по общей основе и русским падежным окончаниям
    parent: dict[str, str] = {s: s for s in unknown_norms}

    def _find(x: str) -> str:
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:
            parent[x], x = root, parent[x]
        return root

    def _union(a: str, b: str) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    buckets: dict[str, list[str]] = {}
    for s in unknown_norms:
        if len(s) >= 3:
            buckets.setdefault(s[:3], []).append(s)
    for bucket in buckets.values():
        bucket.sort()
        for i in range(len(bucket)):
            for j in range(i + 1, len(bucket)):
                if _same_declension_form(bucket[i], bucket[j]):
                    _union(bucket[i], bucket[j])

    components: dict[str, list[str]] = {}
    for s in unknown_norms:
        components.setdefault(_find(s), []).append(s)

    proper_keys_by_lemma: dict[str, str] = {}
    for rec in records:
        if rec["kind"] == "proper" and rec["key"]:
            proper_keys_by_lemma[rec["key"].split(":", 1)[1]] = rec["key"]
    proper_bucket: dict[str, list[str]] = {}
    for lemma_norm in proper_keys_by_lemma:
        proper_bucket.setdefault(lemma_norm[:3], []).append(lemma_norm)

    unknown_group_key: dict[str, str] = {}
    for comp_surfaces in components.values():
        target_key: str | None = None
        best_pref = -1
        for surf in comp_surfaces:
            if len(surf) < 3:
                continue
            for lemma_norm in proper_bucket.get(surf[:3], []):
                if _same_declension_form(surf, lemma_norm):
                    pref = _common_prefix_len(surf, lemma_norm)
                    if pref > best_pref:
                        best_pref = pref
                        target_key = proper_keys_by_lemma[lemma_norm]
        if target_key is None:
            target_key = "heur:" + min(comp_surfaces)
        for surf in comp_surfaces:
            unknown_group_key[surf] = target_key

    groups: dict[str, dict[str, Any]] = {}
    for rec in records:
        key = rec["key"] or unknown_group_key.get(rec["norm"])
        if not key:
            continue
        g = groups.get(key)
        if g is None:
            g = {
                "surfaces": Counter(),
                "raw_lemmas": Counter(),
                "total": 0,
                "mid": 0,
                "evidence": 0,
                "proper": False,
                "unknown": False,
                "lemma_name": "",
            }
            groups[key] = g
        g["surfaces"][rec["surface"]] += 1
        if rec["lemma_raw"]:
            g["raw_lemmas"][rec["lemma_raw"]] += 1
            g["lemma_name"] = _norm_yo(str(rec["lemma_raw"]))
        g["total"] += 1
        if rec["mid"]:
            g["mid"] += 1
        if rec["mid"] or rec["combo"]:
            g["evidence"] += 1
        if rec["kind"] == "proper":
            g["proper"] = True
        elif rec["kind"] == "unknown":
            g["unknown"] = True

    # Отсекаем обычные словарные слова, известные НЕ как имена, если они есть в нижнем регистре
    filtered_groups: list[dict[str, Any]] = []
    for g in groups.values():
        if m.has_dictionary and not g["proper"] and not g["unknown"]:
            if _group_hits_lowercase(g, lowercase_forms, m):
                continue
        filtered_groups.append(g)

    # Позиционная проверка: начало абзаца/предложения/реплики само по себе — не доказательство имени
    candidate_groups = [
        g for g in filtered_groups
        if g["evidence"] >= 2 or (g["evidence"] >= 1 and g["total"] >= 2)
    ]

    # Защита от OCR-опечаток: редкий кандидат (1–3 раза), отличающийся на 1 букву
    # от высокочастотного имени этой же книги (в >= 5 раз чаще), исключается
    display_by_id = {id(g): _group_canonical_display(g) for g in candidate_groups}
    drop_ids: set[int] = set()
    for g in candidate_groups:
        if g["total"] > 3:
            continue
        rare_norm = _norm_yo(display_by_id[id(g)].lower())
        if len(rare_norm) < 3:
            continue
        for other in candidate_groups:
            if other is g or id(other) in drop_ids:
                continue
            if other["total"] < 5 or other["total"] < 5 * g["total"]:
                continue
            other_norm = _norm_yo(display_by_id[id(other)].lower())
            if len(other_norm) < 3:
                continue
            if levenshtein(rare_norm, other_norm) == 1:
                drop_ids.add(id(g))
                break
    kept_groups = [g for g in candidate_groups if id(g) not in drop_ids]

    protected: set[str] = set()
    canonical_scores: list[tuple[int, str]] = []
    seen_surf: set[str] = set()

    for g in kept_groups:
        display = _group_canonical_display(g)
        norm_display = _norm_yo(display.lower())
        if norm_display and norm_display not in seen_surf:
            seen_surf.add(norm_display)
            canonical_scores.append((g["evidence"] + g["total"], display))
        protected.update(_expand_protected_token(display, m))
        for surf in g["surfaces"]:
            protected.update(_expand_protected_token(surf, m))
        for raw_lemma in g["raw_lemmas"]:
            protected.update(_expand_protected_token(raw_lemma, m))

    # Также учитываем явно добавленные пользователем термины/имена
    custom_clean: list[str] = []
    for raw_t in user_terms or []:
        t = " ".join(str(raw_t or "").split()).strip()
        if not t:
            continue
        if t not in custom_clean:
            custom_clean.append(t)
        for part in _WORD_RE.findall(t):
            protected.update(_expand_protected_token(part, m))

    canonical_scores.sort(key=lambda x: (-x[0], x[1].lower()))
    canonical_names = [name for _, name in canonical_scores[:60]]
    return protected, canonical_names


def normalize_term_key(term: str) -> str:
    """Канонический ключ термина для регистронезависимого сравнения (ё → е, пробелы)."""
    return _norm_yo(" ".join(str(term or "").split()).strip().lower())


def normalize_excluded_terms(terms: list[str] | None) -> list[str]:
    """Уникальные очищенные термины пользователя без потери исходного написания."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in terms or []:
        clean = " ".join(str(raw or "").split()).strip()
        key = normalize_term_key(clean)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(clean)
    return out


def filter_auto_names(
    canonical_names: list[str] | None,
    excluded_terms: list[str] | None,
    *,
    user_terms: list[str] | None = None,
) -> list[str]:
    """Исключает из автословаря книги термины, удалённые пользователем."""
    names = list(canonical_names or [])
    excluded_keys = {
        normalize_term_key(t) for t in (excluded_terms or []) if normalize_term_key(t)
    }
    if not excluded_keys:
        return names
    user_keys = {
        normalize_term_key(t) for t in (user_terms or []) if normalize_term_key(t)
    }
    return [
        name
        for name in names
        if normalize_term_key(name) not in excluded_keys
        or normalize_term_key(name) in user_keys
    ]


def apply_excluded_auto_terms(
    protected_forms: set[str] | None,
    canonical_names: list[str] | None,
    excluded_terms: list[str] | None,
    *,
    user_terms: list[str] | None = None,
    morph: RussianMorph | None = None,
) -> tuple[set[str], list[str]]:
    """Убирает исключённые автотермины из промпт-списка и guard-набора словоформ."""
    m = morph or _DEFAULT_MORPH
    forms = set(protected_forms or set())
    names = list(canonical_names or [])
    excluded = normalize_excluded_terms(excluded_terms)
    if not excluded:
        return forms, names
    user_keys = {
        normalize_term_key(t) for t in (user_terms or []) if normalize_term_key(t)
    }
    excluded_keys = {normalize_term_key(t) for t in excluded}
    kept_names = filter_auto_names(names, excluded, user_terms=user_terms)

    removed_forms: set[str] = set()
    for term in excluded:
        if normalize_term_key(term) in user_keys:
            continue
        removed_forms.add(normalize_term_key(term))
        parts = _WORD_RE.findall(term) or [term]
        for part in parts:
            removed_forms.update(_expand_protected_token(part, m))

    kept_forms_guard: set[str] = set()
    for name in kept_names:
        parts = _WORD_RE.findall(name) or [name]
        for part in parts:
            kept_forms_guard.update(_expand_protected_token(part, m))
    forms -= removed_forms - kept_forms_guard
    return forms, kept_names


def _extract_token_spans(paragraph: str) -> list[tuple[str, int, int]]:
    return [(m.group(0), m.start(), m.end()) for m in _WORD_RE.finditer(paragraph)]


def validate_atomic_edit(
    paragraph: str,
    edit: dict[str, Any],
    protected_forms: set[str],
    morph: RussianMorph | None = None,
) -> tuple[bool, str]:
    """Программный guard-фильтр одной атомарной правки до применения в книгу."""
    m = morph or _DEFAULT_MORPH
    if not isinstance(edit, dict):
        return False, "Некорректная структура правки"

    before = str(edit.get("before") or "")
    after = str(edit.get("after") or "")
    category = str(edit.get("category") or "").strip().lower()

    if not before or not after or before == after:
        return False, "Пустая или нулевая правка"
    if "\n" in before or "\r" in before or "\n" in after or "\r" in after:
        return False, "Перенос строки внутри атомарной правки"
    if category not in PROOFREAD_CATEGORIES:
        return False, f"Неизвестная категория «{category}»"
    if paragraph.count(before) != 1:
        return False, "Фрагмент before не встречается в абзаце ровно 1 раз"

    # Защита цифр и чисел
    if _DIGIT_TOKEN_RE.findall(before) != _DIGIT_TOKEN_RE.findall(after):
        return False, "Изменены числа или цифры"

    # Защита прямой речи и кавычек
    q_before = [ch for ch in before if ch in _QUOTE_CHARS]
    q_after = [ch for ch in after if ch in _QUOTE_CHARS]
    if q_before != q_after:
        return False, "Изменены кавычки прямой речи"

    # Защита диалоговых тире (кроме явной типографической замены дефиса/короткого тире на длинное)
    em_b = before.count("—")
    em_a = after.count("—")
    if em_b != em_a:
        if not (category == "типографика" and (before.count("-") + before.count("–")) > (after.count("-") + after.count("–"))):
            return False, "Изменено тире диалога"

    # Защита от сильного изменения длины абзаца (> 5%)
    new_para = paragraph.replace(before, after, 1)
    len_diff = abs(len(new_para) - len(paragraph))
    if len_diff > 1 and (len_diff / max(len(paragraph), 1)) > 0.05:
        return False, "Длина абзаца изменилась более чем на 5%"

    w_before = _WORD_RE.findall(before)
    w_after = _WORD_RE.findall(after)

    # «пунктуация» не должна затрагивать ни одной буквы слов
    if category == "пунктуация":
        if w_before != w_after:
            return False, "Категория «пунктуация» затронула буквы слов"
        return True, "ok"

    # «типографика» не должна менять буквенный состав слов
    if category == "типографика":
        if [w.lower() for w in w_before] != [w.lower() for w in w_after]:
            return False, "Категория «типографика» изменила слова"
        return True, "ok"

    span_start = paragraph.find(before)
    before_tok_spans = _extract_token_spans(before)

    # Проверка защищённых имён / заглавных слов в середине предложения
    sm = difflib.SequenceMatcher(None, w_before, w_after, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        for wi in range(i1, i2):
            tok = w_before[wi]
            tok_l = tok.lower()
            if tok_l in protected_forms or _norm_yo(tok_l) in protected_forms:
                return False, f"Затронуто имя или термин из словаря книги: {tok}"
            if tok[0].isupper():
                abs_pos = span_start + before_tok_spans[wi][1] if wi < len(before_tok_spans) else span_start
                if _is_mid_sentence_cap(paragraph, abs_pos):
                    return False, f"Затронуто слово с заглавной буквы в середине предложения: {tok}"
        for wj in range(j1, j2):
            tok_new_l = w_after[wj].lower()
            if tok_new_l in protected_forms or _norm_yo(tok_new_l) in protected_forms:
                return False, f"Правка формирует защищённое имя: {w_after[wj]}"

        if tag == "replace":
            seg_b = w_before[i1:i2]
            seg_a = w_after[j1:j2]
            if len(seg_b) == 1 and len(seg_a) == 1:
                w1, w2 = seg_b[0], seg_a[0]
                if m.same_lemma_diff_form(w1, w2):
                    return False, f"Изменена грамматическая форма слова ({w1} → {w2})"
                if category == "опечатка":
                    if _norm_yo(w1) == _norm_yo(w2):
                        # Разрешаем восстановление ё только если исходное не путает смысл и без нарушений
                        continue
                    if m.has_dictionary and m.is_known(w1):
                        return False, f"Слово «{w1}» уже есть в словаре"
                    if m.has_dictionary and not m.is_known(w2):
                        return False, f"Исправления «{w2}» нет в словаре"
                    if levenshtein(w1.lower(), w2.lower()) > 2:
                        return False, f"Слишком сильная замена опечатки ({w1} → {w2}, Левенштейн > 2)"
                elif category == "слитно-раздельно":
                    joined_b = _norm_yo(w1.replace("-", ""))
                    joined_a = _norm_yo(w2.replace("-", ""))
                    if joined_b != joined_a:
                        return False, f"В «слитно-раздельно» изменились буквы ({w1} → {w2})"
            else:
                # Слияние / разделение слов допустимо ТОЛЬКО в «слитно-раздельно» с совпадением букв
                joined_b = "".join(_norm_yo(x.replace("-", "")) for x in seg_b)
                joined_a = "".join(_norm_yo(x.replace("-", "")) for x in seg_a)
                if not (category == "слитно-раздельно" and joined_b == joined_a):
                    return False, "Добавлены, удалены или переставлены слова"
        elif tag in ("insert", "delete"):
            return False, "Добавлено или удалено целое слово"

    # Общая проверка длины результата после объединений/делений для слитно-раздельно
    if category == "слитно-раздельно":
        joined_all_b = "".join(_norm_yo(x.replace("-", "")) for x in w_before)
        joined_all_a = "".join(_norm_yo(x.replace("-", "")) for x in w_after)
        if joined_all_b != joined_all_a:
            return False, "При склейке/разделении искажён буквенный состав"

    return True, "ok"


def filter_paragraph_edits(
    paragraph: str,
    raw_edits: list[dict[str, Any]],
    protected_forms: set[str],
    morph: RussianMorph | None = None,
) -> tuple[list[dict[str, Any]], list[tuple[dict[str, Any], str]]]:
    """Отбирает допустимые правки абзаца, отклоняя перезаписи (>5 правок) и конфликты."""
    if not raw_edits:
        return [], []
    if len(raw_edits) > 5:
        return [], [(e, "В одном абзаце больше 5 правок — возможное переписывание") for e in raw_edits]

    m = morph or _DEFAULT_MORPH
    accepted: list[dict[str, Any]] = []
    rejected: list[tuple[dict[str, Any], str]] = []
    occupied: list[tuple[int, int]] = []

    for ed in raw_edits:
        ok, why = validate_atomic_edit(paragraph, ed, protected_forms, morph=m)
        if not ok:
            rejected.append((ed if isinstance(ed, dict) else {"raw": str(ed)}, why))
            continue
        before = str(ed["before"])
        start = paragraph.find(before)
        end = start + len(before)
        if any(not (end <= s or start >= e) for s, e in occupied):
            rejected.append((ed, "Пересечение с другой правкой в абзаце"))
            continue
        occupied.append((start, end))
        accepted.append(dict(ed))
    return accepted, rejected


# ---------------------------------------------------------------------------
# Уровни доверия, группировка и извлечение изменённого предложения (Этап 3)
# ---------------------------------------------------------------------------

_CONFIDENT_SPLIT_JOIN_PAIRS: set[tuple[str, str]] = {
    ("в последствии", "впоследствии"),
    ("впоследствие", "впоследствии"),
    ("потомучто", "потому что"),
    ("таккак", "так как"),
    ("всетаки", "всё-таки"),
    ("всётаки", "всё-таки"),
    ("все таки", "всё-таки"),
    ("всё таки", "всё-таки"),
    ("из за", "из-за"),
    ("изза", "из-за"),
    ("из под", "из-под"),
    ("изпод", "из-под"),
    ("что то", "что-то"),
    ("чтото", "что-то"),
    ("кто то", "кто-то"),
    ("ктото", "кто-то"),
    ("где то", "где-то"),
    ("гдето", "где-то"),
    ("как то", "как-то"),
    ("както", "как-то"),
    ("куда то", "куда-то"),
    ("кудато", "куда-то"),
    ("откуда то", "откуда-то"),
    ("откудато", "откуда-то"),
    ("когда то", "когда-то"),
    ("какой то", "какой-то"),
    ("какая то", "какая-то"),
    ("какое то", "какое-то"),
    ("какие то", "какие-то"),
    ("кто нибудь", "кто-нибудь"),
    ("ктонибудь", "кто-нибудь"),
    ("что нибудь", "что-нибудь"),
    ("чтонибудь", "что-нибудь"),
    ("где нибудь", "где-нибудь"),
    ("как нибудь", "как-нибудь"),
    ("незнаю", "не знаю"),
    ("немогу", "не могу"),
    ("нехочу", "не хочу"),
    ("небыло", "не было"),
    ("небудет", "не будет"),
    ("врядли", "вряд ли"),
    ("вообщем", "в общем"),
}

_CLEAR_CONJ_BEFORE_RE = re.compile(
    r"^[а-яёА-ЯЁ0-9«»\"()]+\s+(?:а|но|зато|однако|чтобы|потому\s+что|так\s+как|хотя|если|"
    r"котор(?:ый|ая|ое|ые|ого|ому|ым|ом|ой|ую|ых|ыми))\b",
    re.IGNORECASE,
)
_REPEATING_I_PAIR_RE = re.compile(r"\bи\b.+\bи\b", re.IGNORECASE)
_SPACE_PUNCT_RE = re.compile(r"\s+([,.;:!?])")
_DUP_PUNCT_RE = re.compile(r"(,,|\?\.)")
_CHTO_BY_QUESTION_LEFT_RE = re.compile(
    r"(?:подумать|дума(?:ть|л[аои]?|ет|ю)|реш(?:ить|ил[аои]?|ает)|зна(?:ть|л[аои]?|ет|ю)|"
    r"пон(?:ять|ял[аои]?)|узна(?:ть|л[аои]?)|спрос(?:ить|ил[аои]?)|гадал[аои]?|интересно|неясно|непонятно)"
    r"[,:\s—–-]*$",
    re.IGNORECASE,
)


_COMMA_BEFORE_REL_RE = re.compile(
    r",\s+(?:котор(?:ый|ая|ое|ые|ого|ому|ым|ом|ой|ую|ых|ыми)|что|чтобы|потому\s+что|так\s+как|хотя|если|где|куда|откуда|когда|пока|а|но|однако|зато)\b",
    re.IGNORECASE,
)


def _is_safe_typo_or_space_edit(before: str, after: str) -> bool:
    if ("-" in before or "–" in before) and "—" in after:
        return True
    if re.sub(r"\s+", " ", before).strip() == re.sub(r"\s+", " ", after).strip():
        return True
    if _SPACE_PUNCT_RE.search(before) and not _SPACE_PUNCT_RE.search(after):
        return True
    if ('"' in before) and ("«" in after or "»" in after) and '"' not in after:
        return True
    if "..." in before and "…" in after and before.replace("...", "…") == after:
        return True
    return False


def _is_obvious_oov_typo_edit(
    before: str,
    after: str,
    *,
    protected_forms: set[str],
    morph: RussianMorph,
) -> bool:
    """True для бесспорной однословной опечатки: before не в словаре/именах, after в словаре, DL 1..2."""
    if not morph.has_dictionary:
        return False
    wb = _WORD_RE.findall(before)
    wa = _WORD_RE.findall(after)
    if not wb or len(wb) != len(wa):
        return False
    diffs = [(x, y) for x, y in zip(wb, wa) if x != y]
    if len(diffs) != 1:
        return False
    w1, w2 = diffs[0]
    if not (w1.isalpha() and w2.isalpha()):
        return False
    if w1[0].isupper() or len(w1) < 3 or len(w2) < 3:
        return False
    if _norm_yo(w1) == _norm_yo(w2):
        return False
    if (
        w1.lower() in protected_forms
        or _norm_yo(w1) in protected_forms
        or w2.lower() in protected_forms
        or _norm_yo(w2) in protected_forms
    ):
        return False
    if morph.same_lemma_diff_form(w1, w2):
        return False
    if morph.is_known(w1) or not morph.is_known(w2):
        return False
    return 1 <= damerau_levenshtein(w1.lower(), w2.lower()) <= 2


def parse_arbiter_response(raw_data: Any, expected_count: int) -> dict[int, tuple[str, str]]:
    """Разбирает ответ пакетного ИИ-арбитра: id -> ('accept'|'reject'|'review', reason)."""
    out: dict[int, tuple[str, str]] = {}
    if not isinstance(raw_data, dict):
        return out
    rows = raw_data.get("results")
    if not isinstance(rows, list):
        return out
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            rid = int(row.get("id"))
        except (TypeError, ValueError):
            continue
        if not (0 <= rid < expected_count):
            continue
        dec = str(row.get("decision") or "").strip().lower()
        if dec not in ARBITER_DECISIONS:
            if "allow" in row:
                dec = "accept" if bool(row.get("allow")) else "reject"
            else:
                dec = "review"
        reason = str(row.get("reason") or "").strip()
        out[rid] = (dec, reason)
    return out


def classify_edit_confidence(
    paragraph: str,
    edit: dict[str, Any],
    *,
    protected_forms: set[str] | None = None,
    morph: RussianMorph | None = None,
) -> str:
    """Делит прошедшую guard-фильтр правку на 'confident' (авто) и 'review' («Проверьте»)."""
    before = str(edit.get("before") or "")
    after = str(edit.get("after") or "")
    category = str(edit.get("category") or "").strip().lower()
    reason_l = str(edit.get("reason") or "").strip().lower()
    model_conf = str(edit.get("confidence") or "medium").strip().lower()
    m = morph or _DEFAULT_MORPH
    pf = protected_forms or set()

    if before and after and before != after and re.sub(r"\s+", " ", before).strip() == re.sub(r"\s+", " ", after).strip():
        # Правка меняет только вид/количество пробелов (не склеивает и не разрывает слова)
        if not _QUOTE_CHARS.intersection(before) and "—" not in before:
            return "confident"

    if category == "типографика":
        if _is_safe_typo_or_space_edit(before, after):
            return "confident"
        return "review"

    if category == "слитно-раздельно":
        b_clean = " ".join(before.lower().split())
        a_clean = " ".join(after.lower().split())
        if (b_clean, a_clean) in _CONFIDENT_SPLIT_JOIN_PAIRS:
            return "confident"
        if "что бы" in b_clean and "чтобы" in a_clean and b_clean.replace("что бы", "чтобы", 1) == a_clean:
            # "что бы ни случилось" и косвенный вопрос ("подумать, что бы сделать") — только на проверку
            pos = paragraph.find(before)
            m_cb = re.search(r"что\s+бы", before, re.IGNORECASE)
            if pos >= 0 and m_cb:
                abs_start = pos + m_cb.start()
                abs_end = pos + m_cb.end()
                left = paragraph[:abs_start].lower()
                tail = paragraph[abs_end : abs_end + 28].lower()
                is_cognitive_left = bool(_CHTO_BY_QUESTION_LEFT_RE.search(left))
                is_infinitive_tail = bool(
                    re.match(
                        r"^\s*(?:делать|сделать|предпринять|выбрать|придумать|ответить|взять|дать|найти|сказать)\b",
                        tail,
                    )
                )
                if (
                    not (is_cognitive_left and is_infinitive_tail)
                    and not re.match(r"^\s*(?:ни|же|ли|он|она|оно|вы|ты|мы|они|там|тут|здесь)\b", tail)
                ):
                    return "confident"
        for src_p, dst_p in _CONFIDENT_SPLIT_JOIN_PAIRS:
            if src_p in b_clean and dst_p in a_clean and b_clean.replace(src_p, dst_p) == a_clean:
                return "confident"
        return "review"

    if category == "пунктуация":
        # Удаление парных знаков препинания или лишнего пробела перед знаком
        if _DUP_PUNCT_RE.search(before) and not _DUP_PUNCT_RE.search(after):
            return "confident"
        if _SPACE_PUNCT_RE.search(before) and not _SPACE_PUNCT_RE.search(after):
            return "confident"
        # Вставка очевидной запятой перед союзами / при повторяющемся "и"
        if after.count(",") == before.count(",") + 1:
            if _CLEAR_CONJ_BEFORE_RE.search(before) and "," not in before:
                return "confident"
            if ("повтор" in reason_l or "однород" in reason_l) and _REPEATING_I_PAIR_RE.search(before):
                return "confident"
            if paragraph.count(before) == 1:
                after_para = paragraph.replace(before, after, 1)
                after_sent = extract_changed_sentence(paragraph, after_para, before, after)[1]
                if "и," not in before and ", и " in after and re.search(r"\bи\b[^.!?]{1,70},\s*и\b", after_sent.lower()):
                    return "confident"
        # Доверяем уверенной однозначной пунктуации от модели (без удаления запятых перед союзами/относительными словами)
        if model_conf == "high":
            if (
                not _DIGIT_TOKEN_RE.search(before)
                and not _QUOTE_CHARS.intersection(before + after)
                and "—" not in before
                and before.count(".") == after.count(".")
                and before.count("!") == after.count("!")
                and before.count("?") == after.count("?")
                and not (_COMMA_BEFORE_REL_RE.search(before) and after.count(",") < before.count(","))
            ):
                return "confident"
        return "review"

    if category == "опечатка":
        if model_conf != "low" and _is_obvious_oov_typo_edit(before, after, protected_forms=pf, morph=m):
            return "confident"
        return "review"

    return "review"


def group_for_edit(category: str, reason: str, before: str = "", after: str = "") -> tuple[str, str]:
    """Возвращает (group_key, group_label) для группировки однотипных правок в списке."""
    cat = str(category or "").strip().lower()
    r_l = str(reason or "").strip().lower()
    if cat == "типографика" or (("дефис" in r_l or "тире" in r_l) and ("-" in before or "–" in before) and "—" in after):
        if "тире" in r_l or ("—" in after and "—" not in before):
            return "typo_dash", "Дефисы → тире"
        if "кавыч" in r_l or ("«" in after and '"' in before):
            return "typo_quotes", "Кавычки → «ёлочки»"
        return "typo_spaces", "Пробелы и типографика"
    if cat == "слитно-раздельно":
        return "join_split", "Слитно или раздельно"
    if cat == "опечатка":
        return "typo", "Опечатки"
    if cat == "пунктуация":
        if "повтор" in r_l or (", и " in after and ", и " not in before):
            return "punct_repeat", "Запятая при повторяющемся «и»"
        if "лишн" in r_l or before.count(",") > after.count(","):
            return "punct_extra", "Лишние знаки препинания"
        return "punct_comma", "Запятые и пунктуация"
    return "other", "Прочие правки"


def classify_typography_change(old_txt: str, new_txt: str) -> tuple[str, str, str]:
    """Определяет (group_key, group_label, human_reason) для детерминированной правки типографики."""
    if ('-' in old_txt or '–' in old_txt) and new_txt.count('—') > old_txt.count('—'):
        return "typo_dash", "Дефисы → тире", "Замена дефиса на длинное тире"
    if '"' in old_txt and ('«' in new_txt or '»' in new_txt):
        return "typo_quotes", "Кавычки → «ёлочки»", "Замена прямых кавычек на «ёлочки»"
    if "\n" in old_txt or "\u00ad" in old_txt:
        return "typo_wrap", "Склейка переносов", "Склеены переносы строк"
    return "typo_spaces", "Пробелы и знаки", "Удалены лишние пробелы и отбивки"


def extract_changed_sentence(
    before_para: str,
    after_para: str,
    span_before: str = "",
    span_after: str = "",
) -> tuple[str, str]:
    """Извлекает только затронутое предложение с многоточием «…» вместо остального абзаца."""
    b_p = str(before_para or "")
    a_p = str(after_para or "")
    if not b_p and not a_p:
        return "", ""

    def _slice_sentence(full_txt: str, needle: str) -> str:
        if not needle:
            return full_txt
        pos = full_txt.find(needle)
        if pos < 0:
            return full_txt
        # Ищем левую границу предложения
        left_pos = 0
        for i in range(pos - 1, -1, -1):
            if full_txt[i] in ".!?…" and (i + 1 < len(full_txt) and full_txt[i + 1].isspace()):
                # Пропускаем инициалы вроде "А. С."
                if full_txt[i] == "." and i > 0 and full_txt[i - 1].isupper() and (i == 1 or full_txt[i - 2].isspace()):
                    continue
                left_pos = i + 2
                while left_pos < pos and full_txt[left_pos].isspace():
                    left_pos += 1
                break
        # Ищем правую границу предложения
        right_pos = len(full_txt)
        start_search = pos + len(needle)
        for i in range(max(0, start_search - 1), len(full_txt)):
            if full_txt[i] in ".!?…":
                if full_txt[i] == "." and i > 0 and full_txt[i - 1].isupper() and (i == 1 or full_txt[i - 2].isspace()):
                    continue
                if i + 1 >= len(full_txt) or full_txt[i + 1].isspace() or full_txt[i + 1] in '»"”)':
                    end_j = i + 1
                    while end_j < len(full_txt) and full_txt[end_j] in '»"”)':
                        end_j += 1
                    right_pos = end_j
                    break
        frag = full_txt[left_pos:right_pos].strip()
        prefix = "… " if left_pos > 0 else ""
        suffix = " …" if right_pos < len(full_txt) else ""
        return f"{prefix}{frag}{suffix}"

    return _slice_sentence(b_p, span_before), _slice_sentence(a_p, span_after)


# ---------------------------------------------------------------------------
# Быстрый офлайн-проход и поиск редких несловарных опечаток (ускорение без потерь)
# ---------------------------------------------------------------------------

OFFLINE_ZERO_AMBIGUITY_SPLIT_JOIN: dict[str, tuple[str, str]] = {
    "потомучто": ("потому что", "Раздельно — союз"),
    "таккак": ("так как", "Раздельно — союз"),
    "всетаки": ("всё-таки", "Дефис — частица"),
    "всётаки": ("всё-таки", "Дефис — частица"),
    "все таки": ("всё-таки", "Дефис — частица"),
    "всё таки": ("всё-таки", "Дефис — частица"),
    "изза": ("из-за", "Дефис — предлог"),
    "из за": ("из-за", "Дефис — предлог"),
    "изпод": ("из-под", "Дефис — предлог"),
    "из под": ("из-под", "Дефис — предлог"),
    "чтото": ("что-то", "Дефис — частица -то"),
    "что то": ("что-то", "Дефис — частица -то"),
    "ктото": ("кто-то", "Дефис — частица -то"),
    "кто то": ("кто-то", "Дефис — частица -то"),
    "гдето": ("где-то", "Дефис — частица -то"),
    "где то": ("где-то", "Дефис — частица -то"),
    "както": ("как-то", "Дефис — частица -то"),
    "как то": ("как-то", "Дефис — частица -то"),
    "кудато": ("куда-то", "Дефис — частица -то"),
    "куда то": ("куда-то", "Дефис — частица -то"),
    "откудато": ("откуда-то", "Дефис — частица -то"),
    "откуда то": ("откуда-то", "Дефис — частица -то"),
    "когда то": ("когда-то", "Дефис — частица -то"),
    "какой то": ("какой-то", "Дефис — частица -то"),
    "какая то": ("какая-то", "Дефис — частица -то"),
    "какое то": ("какое-то", "Дефис — частица -то"),
    "какие то": ("какие-то", "Дефис — частица -то"),
    "кто нибудь": ("кто-нибудь", "Дефис — частица -нибудь"),
    "ктонибудь": ("кто-нибудь", "Дефис — частица -нибудь"),
    "что нибудь": ("что-нибудь", "Дефис — частица -нибудь"),
    "чтонибудь": ("что-нибудь", "Дефис — частица -нибудь"),
    "где нибудь": ("где-нибудь", "Дефис — частица -нибудь"),
    "как нибудь": ("как-нибудь", "Дефис — частица -нибудь"),
    "незнаю": ("не знаю", "Раздельно — глагол"),
    "немогу": ("не могу", "Раздельно — глагол"),
    "нехочу": ("не хочу", "Раздельно — глагол"),
    "небыло": ("не было", "Раздельно — глагол"),
    "небудет": ("не будет", "Раздельно — глагол"),
    "врядли": ("вряд ли", "Раздельно — частица ли"),
    "вообщем": ("в общем", "Раздельно — вводное"),
}

_OFFLINE_SPLIT_ALTS = "|".join(
    re.escape(k).replace(r"\ ", r"\s+")
    for k in sorted(OFFLINE_ZERO_AMBIGUITY_SPLIT_JOIN.keys(), key=len, reverse=True)
)
_OFFLINE_SPLIT_RE = re.compile(
    rf"(?<![А-Яа-яЁёA-Za-z0-9-])({_OFFLINE_SPLIT_ALTS})(?![А-Яа-яЁёA-Za-z0-9-])",
    re.IGNORECASE,
)
_CYR_LOWER_TOKEN_RE = re.compile(r"(?<![А-Яа-яЁёA-Za-z0-9-])([а-яё]{4,})(?![А-Яа-яЁёA-Za-z0-9-])")


def find_offline_confident_edits(
    paragraph: str,
    protected_forms: set[str],
    morph: RussianMorph | None = None,
) -> list[dict[str, Any]]:
    """Мгновенно находит 100%-однозначные склейки/разделения и прогоняет их через guard-фильтр."""
    para = str(paragraph or "")
    if len(para) < 5:
        return []
    raw_edits: list[dict[str, Any]] = []
    seen_before: set[str] = set()
    for m_obj in _OFFLINE_SPLIT_RE.finditer(para):
        src = m_obj.group(1)
        if not src or src == src.upper():
            continue
        key = " ".join(src.lower().split())
        entry = OFFLINE_ZERO_AMBIGUITY_SPLIT_JOIN.get(key)
        if not entry:
            continue
        dst_base, reason = entry
        dst = (dst_base[0].upper() + dst_base[1:]) if src[0].isupper() else dst_base
        if src == dst or src in seen_before or para.count(src) != 1:
            continue
        seen_before.add(src)
        raw_edits.append({
            "before": src,
            "after": dst,
            "category": "слитно-раздельно",
            "reason": reason,
        })
    if not raw_edits:
        return []
    accepted, _ = filter_paragraph_edits(para, raw_edits, protected_forms, morph=morph)
    return accepted


def build_rare_oov_set(
    paragraphs: list[str],
    protected_forms: set[str],
    morph: RussianMorph | None = None,
    max_freq: int = 2,
) -> set[str]:
    """Собирает редкие строчные кириллические слова вне словаря — точный сигнал опечаток без заглавных имён."""
    m = morph or _DEFAULT_MORPH
    if not m.has_dictionary:
        return set()
    counts: Counter[str] = Counter()
    for para in paragraphs or []:
        if not para:
            continue
        for tok in _CYR_LOWER_TOKEN_RE.findall(para):
            if tok in protected_forms or _norm_yo(tok) in protected_forms:
                continue
            counts[tok] += 1
    rare_oov: set[str] = set()
    for tok, cnt in counts.items():
        if cnt <= max_freq and not m.is_known(tok):
            rare_oov.add(tok)
    return rare_oov


# --- Правила и эвристики русского языка (перенесено из backend_core) ---

_HYPHEN_KEEP_PREFIXES = {"по", "из", "во", "кое", "пол", "экс", "вице", "мини", "топ", "веб"}
_PROTECTED_ANCESTORS = {"poem", "stanza", "v", "table", "binary", "subtitle", "code"}
_NON_EDITABLE_P_ANCESTORS = {"title", "description"} | _PROTECTED_ANCESTORS
_PROOFREAD_SKIP_ANCESTORS = {
    "title", "description", "annotation", "epigraph", "cite", "note",
} | _PROTECTED_ANCESTORS
_TYPOGRAPHY_SKIP_ANCESTORS = {"epigraph", "cite", "note"} | _PROTECTED_ANCESTORS

# Регулярные выражения для быстрого умного предфильтра корректуры
_PR_TYPO_RE = re.compile(
    r"(?:\b(?:чтото|ктото|гдето|както|кудато|откудато|всетаки|всётаки|потомучто|"
    r"незнаю|немогу|нехочу|небыло|изза|изпод|врядли|вообщем)\b|"
    r"\b[А-Яа-яЁё]{3,}(?:тца|цца)\b|"
    r"\b([А-Яа-яЁё]{2,})\s+\1\b|"
    r"[А-Яа-яЁё]+[A-Za-z]|[A-Za-z]+[А-Яа-яЁё]|"
    r",,|\?\.)",
    re.IGNORECASE,
)
_PR_LOWER_AFTER_END_RE = re.compile(r"(?<![А-Яа-яЁё])[А-Яа-яЁё]{3,}[.?!]\s+[а-яё]{2,}")
_PR_DOUBLE_DOT_RE = re.compile(r"(?:^|[^.])\.\.(?:[^.]|$)")
_PR_INTRO_START_RE = re.compile(
    r"(?:^|[.;:!?—–«»(\"]\s+)"
    r"(?:кажется|конечно|возможно|наверное|вероятно|видимо|очевидно|пожалуй|кстати|"
    r"впрочем|значит|итак|по-моему|по-видимому|может\s+быть|должно\s+быть|к\s+счастью|к\s+сожалению)"
    r"\s+(?=[А-Яа-яЁё])",
    re.IGNORECASE,
)
_PR_INTRO_MID_RE = re.compile(
    r"[а-яё]{2,}\s+"
    r"(?:конечно|наверное|вероятно|кстати|впрочем|пожалуй|по-моему|по-видимому|к\s+счастью|к\s+сожалению)"
    r"\s+(?=[А-Яа-яЁё])",
    re.IGNORECASE,
)
_PR_VOCATIVE_RE = re.compile(
    r"(?:[А-Яа-яЁё]{2,}\s+(?:дружище|приятель|браток|старик|сынок|ребята|господа|"
    r"коллега|товарищ|командир|капитан|доктор|профессор)\b|"
    r"[а-яё]{2,}\s+[А-ЯЁ][а-яё]{2,}[!?])"
)
_PR_CONJ_RE = re.compile(
    r"\b(?:а|но|зато|что|чтобы|котор[а-яё]+|потому\s+что|так\s+как|хотя|если|когда|пока|"
    r"будто|словно|стоящ[а-яё]+|сидящ[а-яё]+|лежащ[а-яё]+|идущ[а-яё]+|смотрящ[а-яё]+|"
    r"глядя|увидев|услышав|подумав|сказав)\b"
)
_PR_PRECEDING_COMMA_PREP_RE = re.compile(
    r"(?:^|[,;:.!?—–«»(\"])\s*(?:в|во|на|за|по|под|над|при|про|для|без|до|от|из|из-за|"
    r"о|об|обо|к|ко|с|со|у|между|через|перед|после|ради|несмотря\s+на|и|даже)?$",
    re.IGNORECASE,
)
_PR_CLAUSE_SPLIT_RE = re.compile(r"[,.;:!?—–()«»\"]+")


def _has_unpunctuated_conjunction(s: str) -> bool:
    for m in _PR_CONJ_RE.finditer(s):
        left_r = s[:m.start()].rstrip()
        if not left_r:
            continue
        if left_r[-1] in ",;:.!?—–«»(\"-":
            continue
        if _PR_PRECEDING_COMMA_PREP_RE.search(left_r):
            continue
        return True
    return False


def is_suspicious_paragraph_for_proofread(
    text: str,
    *,
    rare_oov_words: set[str] | None = None,
) -> bool:
    """Быстрый локальный предфильтр: определяет, стоит ли отдавать абзац в ИИ-корректуру."""
    s = " ".join(str(text or "").split()).strip()
    if len(s) < 8:
        return False
    if (
        _PR_TYPO_RE.search(s)
        or _PR_LOWER_AFTER_END_RE.search(s)
        or _PR_DOUBLE_DOT_RE.search(s)
        or _PR_INTRO_START_RE.search(s)
        or _PR_INTRO_MID_RE.search(s)
        or _PR_VOCATIVE_RE.search(s)
        or _has_unpunctuated_conjunction(s)
    ):
        return True
    if rare_oov_words:
        for tok in _CYR_LOWER_TOKEN_RE.findall(s):
            if tok in rare_oov_words:
                return True
    for clause in _PR_CLAUSE_SPLIT_RE.split(s):
        if len(clause.split()) >= 16:
            return True
    return False


def apply_compact_replacements(old_text: str, replacements: list) -> str:
    """Безопасно применяет точечные патчи [[было, стало], ...] к исходному абзацу."""
    cur = str(old_text or "")
    if not isinstance(replacements, list):
        return cur
    for pair in replacements:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        src = str(pair[0] or "").strip("\r\n")
        dst = str(pair[1] or "").strip("\r\n")
        if len(src.strip()) < 2 or not dst.strip() or src == dst:
            continue
        ratio = len(dst) / max(len(src), 1)
        if not (0.50 <= ratio <= 1.75):
            continue
        if difflib.SequenceMatcher(None, src.lower(), dst.lower()).ratio() < 0.50:
            continue
        if cur.count(src) == 1:
            cur = cur.replace(src, dst, 1)
    return " ".join(cur.split()).strip()


def fix_typography_text(text: str) -> str:
    """Безопасная детерминированная очистка типографики и пробелов в тексте."""
    if not text:
        return ""
    s = str(text).replace("\u00ad", "")

    # 1. Склейка слоговых переносов через \n (с сохранением приставок по-/из-/...)
    def _join_hyphen(m: re.Match) -> str:
        left, right = m.group(1), m.group(2)
        if left.lower() in _HYPHEN_KEEP_PREFIXES:
            return f"{left}-{right}"
        return f"{left}{right}"

    s = re.sub(r"([А-Яа-яЁёA-Za-z]{2,})-\s*\n\s*([а-яёa-z]{2,})", _join_hyphen, s)

    # 2. Нормализация неразрывных/тонких пробелов, табуляции и переносов строк
    s = re.sub(r"[\u00a0\u2009\t\r\n]+", " ", s)
    s = re.sub(r" {2,}", " ", s).strip()
    if not s:
        return ""

    # 3. Балансные прямые кавычки "..." -> «...» (только при кириллице и без XML/кода)
    if '"' in s and s.count('"') % 2 == 0 and re.search(r"[А-Яа-яЁё]", s):
        if not any(ch in s for ch in ("<", ">", "=")):
            s = re.sub(r'"([^"]+)"', r"«\1»", s)

    # 4. Убираем пробелы перед знаками препинания и сразу после открывающих кавычек/скобок
    s = re.sub(r"\s+([,.;:!?»)])", r"\1", s)
    s = re.sub(r"([«(])\s+", r"\1", s)

    # 5. Восстанавливаем пробел после [,;!?] перед буквой/« (числа 3,14 и URL/точки не трогаем)
    s = re.sub(r"([,;!?])([А-Яа-яЁёA-Za-z«])", r"\1 \2", s)
    s = re.sub(r"([А-Яа-яЁё]):([А-Яа-яЁё])", r"\1: \2", s)

    # 6. Длинное тире в начале диалогов и между словами
    s = re.sub(r"^[-–]\s+", "— ", s)
    s = re.sub(r"(?<=\S)\s+-\s+(?=\S)", " — ", s)
    return re.sub(r" {2,}", " ", s).strip()


# ---------------------------------------------------------------------------
# Профиль русского языка
# ---------------------------------------------------------------------------

from .base import LanguageProfile


class RussianLanguageProfile(LanguageProfile):
    """Русская типографика, предфильтр корректуры и словарь (pymorphy3)."""

    code = "ru"
    name = "Russian"

    @property
    def prompt_language(self) -> str:
        return "ru"

    def detect(self, text: str) -> str:
        sample = str(text or "")
        cyr = sum(1 for ch in sample if "Ѐ" <= ch <= "ӿ")
        return "ru" if cyr >= 4 else "en"

    def typography_rules(self, text: str) -> str:
        return fix_typography_text(text)

    def is_suspicious_paragraph(
        self, text: str, *, rare_oov_words: set[str] | None = None
    ) -> bool:
        return is_suspicious_paragraph_for_proofread(text, rare_oov_words=rare_oov_words)

    def vocab_terms(
        self, paragraphs: list[str], user_terms: list[str] | None = None
    ) -> tuple[set[str], list[str]]:
        return extract_book_proper_nouns(list(paragraphs or []), user_terms=user_terms)

    def rare_oov_words(self, paragraphs: list[str], protected_forms) -> set[str]:
        return build_rare_oov_set(list(paragraphs or []), protected_forms)

    def proofread_system_prompt(self) -> str:
        return (
            "Ты — очень осторожный корректор художественных книг на русском языке.\n"
            "Главный принцип: сомневаешься — НЕ правь!\n"
            "Категории: \"пунктуация\" | \"слитно-раздельно\" | \"опечатка\" | \"типографика\"."
        )
