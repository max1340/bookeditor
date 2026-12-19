# -*- coding: utf-8 -*-
"""Анализ hard-wrap (жёстких переносов строк) и гибридная склейка абзацев.

Модуль намеренно чистый: только ``app.core`` (схемы и, при наличии,
русская морфология). Никаких зависимостей от server/desktop/GUI/сети.

Две ступени:
* Ступень A — детерминированная склейка без ИИ: безопасные обычные
  разрывы внутри предложения (независимо от глобального порога
  ``is_hard_wrap``) и дефисные переносы по строгому словарю.
* Ступень B — отбор спорных стыков и ультракомпактный контракт обмена:
  запрос ``{"pairs": [[id, tail, head], ...]}`` (размер батча 80),
  ответ ``{"merge": [ids]}`` (алиас ``{"m": [ids]}``) с локальной
  mandatory-проверкой и строгой морфологией для ``dehyphen``.
"""

from __future__ import annotations

import json
import re
import statistics
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Any, Iterable, Mapping, Sequence

try:  # Фасад схем ядра; модуль остаётся работоспособным и без него.
    from ..schemas import EditItem  # type: ignore
except Exception:  # pragma: no cover - защита от нестандартного окружения
    EditItem = None  # type: ignore


# ---------------------------------------------------------------------------
# Пороговые константы и защитные множества
# ---------------------------------------------------------------------------

MIN_ELIGIBLE_PARAGRAPHS = 12
MEDIAN_MIN = 45
MEDIAN_MAX = 85
SHORT_BAND_MIN = 45
SHORT_BAND_MAX = 85
SHORT_BAND_RATIO_MIN = 0.55
UNTERMINATED_RATIO_MIN = 0.40

STAT_TERMINAL_CHARS = ".!?…"
PLAIN_TERMINAL_CHARS = ".!?…:;»\")”’]"

JOIN_WINDOW_CHARS = 100
AI_BATCH_SIZE = 80
AI_BATCH_SIZE_MIN = 60
AI_BATCH_SIZE_MAX = 100
SUPPORTED_JOINS = ("space", "dehyphen", "keep_hyphen")

# Собственные защитные множества (без прямой зависимости от fb2.py).
PROTECTED_ANCESTORS = frozenset(
    {
        "poem",
        "stanza",
        "v",
        "table",
        "tr",
        "td",
        "th",
        "epigraph",
        "cite",
        "note",
        "footnote",
        "title",
        "description",
        "annotation",
        "subtitle",
        "code",
        "binary",
    }
)
NOTES_BODY_NAMES = frozenset({"notes", "footnotes"})

DIALOG_PREFIXES = ("—", "–", "-")

# Слова с обязательным дефисом, который нельзя «съедать» при склейке.
HYPHEN_KEEP_PREFIXES = frozenset(
    {
        "кое",
        "кто",
        "что",
        "где",
        "когда",
        "куда",
        "откуда",
        "почему",
        "зачем",
        "как",
        "какой",
        "какая",
        "какое",
        "какие",
        "какого",
        "какому",
        "каким",
        "каком",
        "который",
        "которая",
        "которое",
        "которые",
        "чей",
        "чья",
        "чьё",
        "чьи",
        "сколько",
        "по",
        "из",
        "во",
        "пол",
        "полу",
        "экс",
        "вице",
        "мини",
        "топ",
        "веб",
        "ярко",
        "тёмно",
        "светло",
        "бледно",
        "нежно",
    }
)
HYPHEN_KEEP_SUFFIXES = frozenset({"то", "либо", "нибудь", "таки", "ка", "де", "с"})


def _norm_hyphen_part(value: str) -> str:
    """Нормализация части дефисного слова: нижний регистр, ``ё -> е``, без дефисов."""
    return str(value or "").strip("-").strip().lower().replace("ё", "е")


_HYPHEN_KEEP_PREFIXES_NORM = frozenset(
    _norm_hyphen_part(w) for w in HYPHEN_KEEP_PREFIXES
)
_HYPHEN_KEEP_SUFFIXES_NORM = frozenset(
    _norm_hyphen_part(w) for w in HYPHEN_KEEP_SUFFIXES
)

_LIST_RE = re.compile(r"^\s*(?:[•*·▪▫◦‣]|\d{1,3}[.)]|[A-Za-zА-Яа-яЁё][.)])\s+")
_FOOTNOTE_RE = re.compile(r"^\s*(?:\[\d+\]|[¹²³⁴⁵⁶⁷⁸⁹⁰]+|[*†‡])\s*")
_RIGHT_PLAIN_RE = re.compile(r"^[\s]*[\"'«„]?[a-zа-яё,;:()\[\]]")
_RIGHT_UPPER_RE = re.compile(r"^\s*[\"'«„]?[A-ZА-ЯЁ]")
_HYPHEN_LEFT_RE = re.compile(r"([A-Za-zА-Яа-яЁё]{2,})-$")
_HYPHEN_RIGHT_RE = re.compile(r"^([a-zа-яё]+)")

_UNSET = object()


# ---------------------------------------------------------------------------
# Структуры данных
# ---------------------------------------------------------------------------


@dataclass
class HardWrapStats:
    """Статистика длин абзацев для автоопределения жёсткого переноса."""

    eligible_paragraphs: int = 0
    median_length: float = 0.0
    short_band_count: int = 0
    short_band_ratio: float = 0.0
    unterminated_count: int = 0
    unterminated_ratio: float = 0.0
    is_hard_wrap: bool = False
    reason: str = ""


@dataclass
class WrapPair:
    """Пара соседних абзацев, образующих возможный разрыв строки."""

    pair_id: str = ""
    a: Any = None
    b: Any = None
    a_idx: int = 0
    b_idx: int = 0
    left_text: str = ""
    right_text: str = ""
    chapter: str = ""
    left_window: str = ""
    right_window: str = ""
    kind: str = "plain"
    ai_id: int = -1


@dataclass
class MergeDecision:
    """Решение по паре: склеить или пропустить."""

    pair_id: str = ""
    action: str = "skip"
    join: str = "space"
    source: str = "deterministic"
    reason: str = ""


@dataclass
class HardWrapPlan:
    """Результат планирования: детерминированные склейки и спорные пары."""

    stats: HardWrapStats = field(default_factory=HardWrapStats)
    deterministic_decisions: list[MergeDecision] = field(default_factory=list)
    ambiguous_pairs: list[WrapPair] = field(default_factory=list)
    deterministic_pairs: list[WrapPair] = field(default_factory=list)
    skipped_protected: int = 0
    skipped_empty: int = 0
    skipped_keep_hyphen: int = 0
    skipped_unknown_word: int = 0
    skipped_not_wrap: int = 0


@dataclass
class AppliedMerge:
    """Применённая в обратном порядке склейка."""

    pair_id: str
    a_idx: int
    b_idx: int
    join: str
    merged_text: str
    source: str = ""


# ---------------------------------------------------------------------------
# Внутреннее представление абзаца и извлечение метаданных
# ---------------------------------------------------------------------------


@dataclass
class _Para:
    index: int
    text: str
    chapter: str = ""
    parent_id: str = ""
    ancestors: tuple[str, ...] = ()
    body_name: str = ""
    nested: bool = False
    is_title: bool = False
    is_list_item: bool = False
    is_footnote: bool = False
    is_dialog: bool = False
    raw: Any = None


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _local_tag(tag: Any) -> str:
    txt = str(tag or "").strip()
    if "}" in txt:
        txt = txt.rsplit("}", 1)[-1]
    if ":" in txt:
        txt = txt.rsplit(":", 1)[-1]
    return txt.strip().lower()


def _as_ancestors(value: Any) -> tuple[str, ...]:
    if not value:
        return ()
    if isinstance(value, str):
        parts = re.split(r"[\s,;]+", value.strip())
    elif isinstance(value, Iterable):
        parts = [str(v) for v in value]
    else:
        parts = [str(value)]
    return tuple(t for t in (_local_tag(p) for p in parts) if t)


def _flag(obj: Any, *names: str) -> bool:
    for name in names:
        val = _get(obj, name, None)
        if isinstance(val, bool):
            if val:
                return True
        elif isinstance(val, (int, float)):
            if val > 0:
                return True
        elif isinstance(val, str) and val.strip():
            return True
        elif isinstance(val, (list, tuple, set, frozenset)) and len(val) > 0:
            return True
    return False


def _to_para(obj: Any, fallback_index: int) -> _Para:
    if isinstance(obj, _Para):
        return obj
    if isinstance(obj, str):
        return _Para(index=fallback_index, text=obj, raw=obj)

    raw_index = _get(obj, "index", None)
    try:
        index = int(raw_index) if raw_index is not None else fallback_index
    except (TypeError, ValueError):
        index = fallback_index

    text = str(_get(obj, "text", "") or "")
    chapter = str(_get(obj, "chapter", "") or "")

    parent_raw = _get(obj, "parent_id", None)
    if parent_raw is None:
        parent_raw = _get(obj, "parent_container", None)
    if parent_raw is None:
        parent_raw = _get(obj, "parent", None)
    parent_id = str(parent_raw) if parent_raw is not None else ""

    ancestors = _as_ancestors(
        _get(obj, "ancestors", None)
        or _get(obj, "ancestor_tags", None)
        or _get(obj, "ancestors_tags", None)
    )
    # Если сам элемент имеет тег защищённого типа — тоже учитываем.
    own_tag = _local_tag(
        _get(obj, "tag", None) or _get(obj, "element_tag", None) or ""
    )
    if own_tag and own_tag in PROTECTED_ANCESTORS:
        ancestors = ancestors + (own_tag,)

    body_raw = _get(obj, "body_name", None)
    if body_raw is None:
        body_raw = _get(obj, "body", None)
    body_name = str(body_raw or "").strip().lower()
    if body_name and " " in body_name:
        body_name = body_name.split()[-1]

    nested = _flag(
        obj,
        "has_nested_elements",
        "has_nested",
        "nested_elements",
        "nested_tags",
        "inline_tags",
        "has_inline_markup",
        "nested",
    )
    is_title = _flag(obj, "is_title", "is_heading", "is_header")
    is_list_item = _flag(obj, "is_list_item", "is_list", "list_item")
    is_footnote = _flag(obj, "is_footnote", "is_note", "footnote")
    is_dialog = _flag(obj, "is_dialog", "dialog")

    return _Para(
        index=index,
        text=text,
        chapter=chapter,
        parent_id=parent_id,
        ancestors=ancestors,
        body_name=body_name,
        nested=nested,
        is_title=is_title,
        is_list_item=is_list_item,
        is_footnote=is_footnote,
        is_dialog=is_dialog,
        raw=obj,
    )


def _as_paras(paragraphs: Sequence[Any]) -> list[_Para]:
    return [_to_para(p, i) for i, p in enumerate(paragraphs)]


# ---------------------------------------------------------------------------
# Защита содержимого
# ---------------------------------------------------------------------------


def _is_dialog_text(text: str) -> bool:
    stripped = str(text or "").lstrip()
    return bool(stripped) and stripped.startswith(DIALOG_PREFIXES)


def _is_list_text(text: str) -> bool:
    return bool(_LIST_RE.match(str(text or "")))


def _is_footnote_text(text: str) -> bool:
    return bool(_FOOTNOTE_RE.match(str(text or "")))


def single_paragraph_protection_reason(
    p: Any, *, allow_dialog: bool = False
) -> str | None:
    """Причина, по которой абзац нельзя склеивать с соседним (или ``None``).

    ``allow_dialog=True`` — абзац стоит СЛЕВА в паре: оборванная реплика
    диалога может продолжаться на следующей строке, поэтому тире в начале
    левого абзаца не запрещает склейку. Правый абзац с тире — это начало
    новой реплики, он защищён всегда.
    """
    para = p if isinstance(p, _Para) else _to_para(p, 0)
    if not para.text.strip():
        return "empty"

    if para.ancestors:
        for anc in para.ancestors:
            if anc in PROTECTED_ANCESTORS:
                return f"protected_ancestor:{anc}"
    if para.body_name in NOTES_BODY_NAMES:
        return "body_notes"
    if para.nested:
        return "nested_elements"
    if para.is_title:
        return "title"
    if para.is_list_item:
        return "list_item"
    if para.is_footnote:
        return "footnote"
    if not allow_dialog:
        if para.is_dialog:
            return "dialog"
        if _is_dialog_text(para.text):
            return "dialog"
    if _is_list_text(para.text):
        return "list_item"
    if _is_footnote_text(para.text):
        return "footnote"
    return None


def pair_protection_reason(left: Any, right: Any) -> str | None:
    """Причина запрета склейки пары соседних абзацев (или ``None``)."""
    lp = left if isinstance(left, _Para) else _to_para(left, 0)
    rp = right if isinstance(right, _Para) else _to_para(right, 1)
    lr = single_paragraph_protection_reason(lp, allow_dialog=True)
    if lr:
        return lr
    rr = single_paragraph_protection_reason(rp)
    if rr:
        return rr
    if lp.parent_id and rp.parent_id and lp.parent_id != rp.parent_id:
        return "different_parent"
    if lp.chapter and rp.chapter and lp.chapter != rp.chapter:
        return "different_container"
    return None


def can_merge_pair(left: Any, right: Any) -> bool:
    """True, если пара проходит защиту содержимого."""
    return pair_protection_reason(left, right) is None


# ---------------------------------------------------------------------------
# Морфология
# ---------------------------------------------------------------------------


def default_morph(profile=None) -> Any:
    """RussianMorph по умолчанию или ``None``, если он недоступен."""
    try:
        from ..languages.base import get_language_profile  # локальный импорт ради изоляции

        factory = (profile or get_language_profile("ru")).morph_factory
        morph = factory() if factory else None
        if getattr(morph, "has_dictionary", False):
            return morph
    except Exception:
        pass
    return None


def _morph_available(morph: Any) -> bool:
    if morph is None:
        return False
    if hasattr(morph, "has_dictionary"):
        try:
            return bool(morph.has_dictionary)
        except Exception:
            return False
    return callable(getattr(morph, "is_known", None))


def _word_known(morph: Any, word: str) -> bool | None:
    """``True``/``False`` — ответ морфологии; ``None`` — морфология недоступна."""
    if not _morph_available(morph):
        return None
    checker = getattr(morph, "is_known", None)
    if not callable(checker):
        return None
    try:
        return bool(checker(str(word)))
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Автоопределение hard-wrap
# ---------------------------------------------------------------------------


def _analyze_paras(paras: Sequence[_Para]) -> HardWrapStats:
    eligible: list[_Para] = []
    for p in paras:
        if not p.text.strip():
            continue
        if single_paragraph_protection_reason(p) is not None:
            continue
        eligible.append(p)

    lengths = [len(p.text.strip()) for p in eligible]
    n = len(lengths)
    median = float(statistics.median(lengths)) if lengths else 0.0
    short_band_count = sum(1 for ln in lengths if SHORT_BAND_MIN <= ln <= SHORT_BAND_MAX)
    short_band_ratio = (short_band_count / n) if n else 0.0
    unterminated_count = sum(
        1
        for p in eligible
        if p.text.strip()[-1:] not in STAT_TERMINAL_CHARS
    )
    unterminated_ratio = (unterminated_count / n) if n else 0.0

    failures: list[str] = []
    if n < MIN_ELIGIBLE_PARAGRAPHS:
        failures.append(
            f"мало допустимых абзацев: {n} < {MIN_ELIGIBLE_PARAGRAPHS}"
        )
    if not (MEDIAN_MIN <= median <= MEDIAN_MAX):
        failures.append(
            f"медиана длины {median:.1f} вне диапазона {MEDIAN_MIN}–{MEDIAN_MAX}"
        )
    if short_band_ratio < SHORT_BAND_RATIO_MIN:
        failures.append(
            f"доля строк {SHORT_BAND_MIN}–{SHORT_BAND_MAX} символов "
            f"{short_band_ratio:.2f} < {SHORT_BAND_RATIO_MIN:.2f}"
        )
    if unterminated_ratio < UNTERMINATED_RATIO_MIN:
        failures.append(
            f"доля строк без финальной пунктуации "
            f"{unterminated_ratio:.2f} < {UNTERMINATED_RATIO_MIN:.2f}"
        )

    is_hw = not failures
    if is_hw:
        reason = (
            "обнаружен жёсткий перенос строк: "
            f"абзацев {n}, медиана {median:.1f}, "
            f"короткие {short_band_ratio:.2f}, "
            f"без финальной пунктуации {unterminated_ratio:.2f}"
        )
    else:
        reason = "; ".join(failures)

    return HardWrapStats(
        eligible_paragraphs=n,
        median_length=median,
        short_band_count=short_band_count,
        short_band_ratio=short_band_ratio,
        unterminated_count=unterminated_count,
        unterminated_ratio=unterminated_ratio,
        is_hard_wrap=is_hw,
        reason=reason,
    )


def analyze_hard_wrap(paragraphs: Sequence[Any]) -> HardWrapStats:
    """Посчитать статистику длин и определить, является ли вёрстка hard-wrap."""
    return _analyze_paras(_as_paras(paragraphs))


# ---------------------------------------------------------------------------
# Вспомогательные функции распознавания разрывов
# ---------------------------------------------------------------------------


def make_pair_id(a_idx: int, b_idx: int, left_text: str, right_text: str) -> str:
    """Детерминированный уникальный идентификатор пары абзацев."""
    digest = sha256(
        (str(left_text) + "\x00" + str(right_text)).encode("utf-8")
    ).hexdigest()[:16]
    return f"{int(a_idx)}:{int(b_idx)}:{digest}"


def _left_window(text: str) -> str:
    return str(text)[-JOIN_WINDOW_CHARS:]


def _right_window(text: str) -> str:
    return str(text)[:JOIN_WINDOW_CHARS]


def _make_pair(left: _Para, right: _Para, kind: str) -> WrapPair:
    return WrapPair(
        pair_id=make_pair_id(left.index, right.index, left.text, right.text),
        a=left.raw,
        b=right.raw,
        a_idx=left.index,
        b_idx=right.index,
        left_text=left.text,
        right_text=right.text,
        chapter=left.chapter or right.chapter,
        left_window=_left_window(left.text),
        right_window=_right_window(right.text),
        kind=kind,
    )


def hyphen_word_parts(left_text: str, right_text: str) -> tuple[str, str] | None:
    """Вернуть (левая_часть, правая_часть) для дефисного переноса или ``None``."""
    left = str(left_text or "").rstrip()
    if not left.endswith("-"):
        return None
    lm = _HYPHEN_LEFT_RE.search(left)
    if not lm:
        return None
    right = str(right_text or "").lstrip()
    rm = _HYPHEN_RIGHT_RE.match(right)
    if not rm:
        return None
    return lm.group(1), rm.group(1)


def is_mandatory_hyphen(left_word: str, right_word: str) -> bool:
    """True для слов с обязательным дефисом (кое-кто, кто-то, ярко-красный и т.п.).

    Сравнение ведётся по нормализованной форме (нижний регистр, ``ё -> е``),
    чтобы «темно-» и «тёмно-» одинаково защищались.
    """
    lw = _norm_hyphen_part(left_word)
    rw = _norm_hyphen_part(right_word)
    return lw in _HYPHEN_KEEP_PREFIXES_NORM or rw in _HYPHEN_KEEP_SUFFIXES_NORM


_CLOSERS = "»\")”’]"
_CORE_TERMINAL_CHARS = ".!?…:;"


def _left_ends_terminal(text: str) -> bool:
    """Строка закончена, если перед закрывающими кавычками/скобками стоит
    конечная пунктуация. ``слово»`` или ``(слово)`` — не конец предложения,
    а ``слово.»`` — конец."""
    stripped = str(text or "").rstrip()
    if not stripped:
        return True
    core = stripped.rstrip(_CLOSERS)
    if not core:
        return True
    return core[-1] in _CORE_TERMINAL_CHARS


_LOCAL_WRAP_RADIUS = 3
_LOCAL_WRAP_MIN_UNTERMINATED = 3


def _local_wrap_flags(paras: Sequence["_Para"]) -> list[bool]:
    """Для каждой пары (i, i+1): стоит ли она в зоне жёсткого переноса.

    Глобальный порог ``is_hard_wrap`` плохо работает на «грязных» книгах, где
    разрывы встречаются пачками, а остальной текст нормальный. Локальный
    признак: среди соседних абзацев (±3) не меньше трёх обрываются без
    конечной пунктуации.
    """
    n = len(paras)
    open_ends = [
        1 if (p.text.strip() and not _left_ends_terminal(p.text)) else 0
        for p in paras
    ]
    flags: list[bool] = []
    for i in range(n):
        lo = max(0, i - _LOCAL_WRAP_RADIUS)
        hi = min(n, i + _LOCAL_WRAP_RADIUS + 2)
        flags.append(sum(open_ends[lo:hi]) >= _LOCAL_WRAP_MIN_UNTERMINATED)
    return flags


def _is_plain_break(left_text: str, right_text: str) -> bool:
    left = str(left_text or "").strip()
    right = str(right_text or "").strip()
    if not left or not right:
        return False
    if _left_ends_terminal(left):
        return False
    return bool(_RIGHT_PLAIN_RE.match(right))


def _is_uppercase_break(left_text: str, right_text: str) -> bool:
    left = str(left_text or "").strip()
    right = str(right_text or "").strip()
    if not left or not right:
        return False
    if _left_ends_terminal(left):
        return False
    return bool(_RIGHT_UPPER_RE.match(right))


def _is_dot_continuation(left_text: str, right_text: str) -> bool:
    left = str(left_text or "").rstrip()
    right = str(right_text or "").lstrip()
    if not left.endswith(".") or not right:
        return False
    return bool(re.match(r"^[\"'«„]?[a-zа-яё]", right))


def merge_texts(left_text: str, right_text: str, join: str) -> str:
    """Склеить два текста способом ``space`` или ``dehyphen``."""
    left = str(left_text or "")
    right = str(right_text or "")
    if join == "keep_hyphen":
        return left.rstrip() + right.lstrip()
    if join == "dehyphen":
        left_stripped = left.rstrip()
        if left_stripped.endswith("-"):
            left_stripped = left_stripped[:-1]
        return left_stripped + right.lstrip()
    return left.rstrip() + " " + right.lstrip()


# ---------------------------------------------------------------------------
# Ступень A + B: планирование
# ---------------------------------------------------------------------------


def _deterministic_merge(
    pair: WrapPair, join: str, reason: str
) -> MergeDecision:
    return MergeDecision(
        pair_id=pair.pair_id,
        action="merge",
        join=join,
        source="deterministic",
        reason=reason,
    )


def plan_hard_wrap(
    paragraphs: Sequence[Any],
    *,
    morph: Any = _UNSET,
    profile=None,
    stats: HardWrapStats | None = None,
) -> HardWrapPlan:
    """Построить план склейки: детерминированные решения и спорные пары."""
    paras = _as_paras(paragraphs)
    if morph is _UNSET:
        morph = default_morph(profile)
    if stats is None:
        stats = _analyze_paras(paras)

    plan = HardWrapPlan(stats=stats)
    local_wrap = _local_wrap_flags(paras)

    for i in range(len(paras) - 1):
        left = paras[i]
        right = paras[i + 1]
        if profile and (profile.protected_text(left.text) or profile.protected_text(right.text)):
            plan.skipped_protected += 1
            continue
        protection = pair_protection_reason(left, right)
        if protection is not None:
            if protection == "empty":
                plan.skipped_empty += 1
            else:
                plan.skipped_protected += 1
            continue

        # Дефисный перенос.
        parts = hyphen_word_parts(left.text, right.text)
        if parts is not None:
            left_word, right_word = parts
            if profile is not None and profile.join_hyphen:
                word = profile.join_hyphen(left_word, right_word)
                join = "dehyphen" if word == left_word + right_word else "keep_hyphen"
                pair = _make_pair(left, right, "hyphen")
                plan.deterministic_pairs.append(pair)
                plan.deterministic_decisions.append(
                    _deterministic_merge(pair, join, "Rejoin line break")
                )
                continue
            # Mandatory-защита приоритетнее словаря: даже если склеенная форма
            # есть в OpenCorpora (например, «яркокрасный»), дефис сохраняем.
            if is_mandatory_hyphen(left_word, right_word):
                plan.skipped_keep_hyphen += 1
                continue
            combined = left_word + right_word
            known = _word_known(morph, combined)
            if known is True:
                pair = _make_pair(left, right, "hyphen")
                plan.deterministic_pairs.append(pair)
                plan.deterministic_decisions.append(
                    _deterministic_merge(pair, "dehyphen", "слово подтверждено словарём")
                )
                continue
            if known is None:
                # Морфология недоступна: спорный случай. В ИИ — только при
                # подтверждённом hard-wrap, иначе не трогаем.
                if stats.is_hard_wrap:
                    plan.ambiguous_pairs.append(_make_pair(left, right, "hyphen"))
                else:
                    plan.skipped_not_wrap += 1
                continue
            plan.skipped_unknown_word += 1
            continue

        # Обычный разрыв строки: безопасная локальная склейка выполняется
        # независимо от глобального порога is_hard_wrap.
        if _is_plain_break(left.text, right.text):
            pair = _make_pair(left, right, "plain")
            plan.deterministic_pairs.append(pair)
            plan.deterministic_decisions.append(
                _deterministic_merge(pair, "space", "жёсткий перенос строк")
            )
            continue

        # Ступень B: обрыв без терминальной пунктуации перед заглавной буквой.
        # В ИИ — только при подтверждённом hard-wrap.
        if _is_uppercase_break(left.text, right.text):
            if stats.is_hard_wrap or local_wrap[i]:
                plan.ambiguous_pairs.append(_make_pair(left, right, "plain"))
            else:
                plan.skipped_not_wrap += 1
            continue

        # Ступень B: разрыв с точкой, следующая строка продолжается со строчной
        # буквы (сокращение/продолжение мысли). Только при подтверждённом
        # hard-wrap.
        if _is_dot_continuation(left.text, right.text):
            if stats.is_hard_wrap or local_wrap[i]:
                plan.ambiguous_pairs.append(_make_pair(left, right, "plain"))
            else:
                plan.skipped_not_wrap += 1
            continue

        plan.skipped_not_wrap += 1

    return plan


# ---------------------------------------------------------------------------
# Ступень B: батчи и разбор ответа ИИ
# ---------------------------------------------------------------------------


def _pair_ai_id(pair: WrapPair, fallback_index: int) -> int:
    ai_id = getattr(pair, "ai_id", -1)
    if isinstance(ai_id, int) and not isinstance(ai_id, bool) and ai_id >= 0:
        return ai_id
    return fallback_index


def build_ai_id_map(pairs: Sequence[WrapPair]) -> dict[int, WrapPair]:
    """Сопоставление числового ``id`` -> :class:`WrapPair` для разбора ответа ИИ."""
    return {_pair_ai_id(pair, idx): pair for idx, pair in enumerate(pairs)}


def build_ai_batches(
    pairs: Sequence[WrapPair], batch_size: int = AI_BATCH_SIZE
) -> list[dict[str, Any]]:
    """Разбить спорные пары на ультракомпактные JSON-батчи (по умолчанию 80).

    Новый контракт ступени B:
    * каждой паре присваивается стабильный числовой ``ai_id`` (индекс в
      переданном списке ``pairs``); он сохраняется в :attr:`WrapPair.ai_id`;
    * батч имеет вид ``{"pairs": [[id, tail, head], ...]}``, где ``tail`` —
      последние ~100 символов левого фрагмента (``left_window``), ``head`` —
      первые ~100 символов правого (``right_window``);
    * ``kind`` (``plain``/``hyphen``) и ``pair_id`` в JSON не передаются и
      остаются в :class:`WrapPair` / доступны через :func:`build_ai_id_map`.
    """
    try:
        size = int(batch_size)
    except (TypeError, ValueError):
        size = AI_BATCH_SIZE
    if size <= 0:
        size = AI_BATCH_SIZE

    batches: list[dict[str, Any]] = []
    for start in range(0, len(pairs), size):
        chunk = pairs[start : start + size]
        compact: list[list[Any]] = []
        for offset, pair in enumerate(chunk):
            ai_id = start + offset
            pair.ai_id = ai_id
            tail = pair.left_window or _left_window(pair.left_text)
            head = pair.right_window or _right_window(pair.right_text)
            compact.append([ai_id, tail, head])
        batches.append({"pairs": compact})
    return batches


def _load_ai_payload(response: Any) -> dict[str, Any]:
    if isinstance(response, Mapping):
        return dict(response)
    if isinstance(response, str):
        text = response.strip()
        if text.startswith("```"):
            text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
            text = re.sub(r"\s*```$", "", text)
        try:
            loaded = json.loads(text)
        except Exception:
            return {}
        return dict(loaded) if isinstance(loaded, Mapping) else {}
    return {}


def _extract_merge_ids(payload: Mapping[str, Any]) -> list[Any]:
    for key in ("merge", "m"):
        if key in payload:
            raw = payload.get(key)
            return raw if isinstance(raw, list) else []
    return []


def _coerce_ai_id(value: Any) -> int | None:
    """Привести элемент ``merge`` к неотрицательному int; иначе ``None``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        return int(value) if value.is_integer() and value >= 0 else None
    if isinstance(value, str):
        txt = value.strip()
        return int(txt) if txt.isdigit() else None
    return None


def parse_ai_response(
    response: Any,
    pairs: Sequence[WrapPair],
    *,
    morph: Any = _UNSET,
    profile=None,
) -> list[MergeDecision]:
    """Разобрать компактный ответ ИИ ``{"merge": [ids]}`` (алиас ``{"m": [...]}``).

    Возвращает по одному :class:`MergeDecision` (``source="ai"``) на каждую
    переданную пару в исходном порядке. ``id`` пары — её :attr:`WrapPair.ai_id`
    (присвоен :func:`build_ai_batches`), либо позиция в ``pairs``.

    Правила разбора:
    * модель перечисляет только числовые id пар, которые нужно склеить;
    * неизвестные, нечисловые и повторяющиеся id игнорируются;
    * отсутствующие в списке id получают ``action="skip"``;
    * ``kind="plain"`` -> ``join="space"``;
    * ``kind="hyphen"`` -> ``join="dehyphen"`` только после повторной
      mandatory-проверки и строгой морфологии ``is_known()``;
    * некорректный JSON не поднимает исключение — все пары получают ``skip``.

    В ответе модели не должно быть ``results``/``join``/``pair_id``.
    """
    if morph is _UNSET:
        morph = default_morph(profile)
    payload = _load_ai_payload(response)
    raw_merge = _extract_merge_ids(payload)

    requested: set[int] = set()
    for entry in raw_merge:
        ai_id = _coerce_ai_id(entry)
        if ai_id is not None:
            requested.add(ai_id)

    decisions: list[MergeDecision] = []
    for idx, pair in enumerate(pairs):
        pid = pair.pair_id
        aid = _pair_ai_id(pair, idx)
        if aid not in requested:
            decisions.append(
                MergeDecision(pid, "skip", "space", "ai", "not_merged")
            )
            continue

        kind = str(getattr(pair, "kind", "plain") or "plain")
        if kind == "hyphen":
            parts = hyphen_word_parts(pair.left_text, pair.right_text)
            if parts is None:
                decisions.append(
                    MergeDecision(pid, "skip", "space", "ai", "not_hyphen_break")
                )
                continue
            left_word, right_word = parts
            if is_mandatory_hyphen(left_word, right_word):
                decisions.append(
                    MergeDecision(pid, "skip", "space", "ai", "mandatory_hyphen")
                )
                continue
            known = _word_known(morph, left_word + right_word) is True
            if not known:
                decisions.append(
                    MergeDecision(pid, "skip", "space", "ai", "dehyphen_unverified")
                )
                continue
            decisions.append(
                MergeDecision(pid, "merge", "dehyphen", "ai", "ai_confirmed")
            )
            continue

        decisions.append(
            MergeDecision(pid, "merge", "space", "ai", "ai_confirmed")
        )

    return decisions


# ---------------------------------------------------------------------------
# Применение решений в обратном порядке
# ---------------------------------------------------------------------------


def apply_merge_decisions_reverse(
    paragraphs: Sequence[Any],
    pairs: Sequence[WrapPair],
    decisions: Iterable[MergeDecision] | Mapping[str, MergeDecision],
) -> list[AppliedMerge]:
    """Применить склейки от конца документа к началу.

    Обратный порядок не даёт индексам «съезжать»: соседние пары вида
    (i, i+1) и (i+1, i+2) применяются без потери, образуя одну строку.
    """
    pair_map = {p.pair_id: p for p in pairs}
    if isinstance(decisions, Mapping):
        decision_values = list(decisions.values())
    else:
        decision_values = list(decisions)

    selected: list[tuple[WrapPair, MergeDecision]] = []
    seen: set[str] = set()
    for decision in decision_values:
        if not isinstance(decision, MergeDecision):
            continue
        if decision.action != "merge" or decision.join not in SUPPORTED_JOINS:
            continue
        if decision.pair_id in seen:
            continue
        pair = pair_map.get(decision.pair_id)
        if pair is None:
            continue
        seen.add(decision.pair_id)
        selected.append((pair, decision))

    slots: list[str | None] = [
        str(_get(p, "text", p) if not isinstance(p, str) else p)
        for p in paragraphs
    ]

    selected.sort(key=lambda item: (item[0].b_idx, item[0].a_idx), reverse=True)

    applied: list[AppliedMerge] = []
    for pair, decision in selected:
        a, b = int(pair.a_idx), int(pair.b_idx)
        if a < 0 or b < 0 or a >= len(slots) or b >= len(slots):
            continue
        if b != a + 1:
            continue
        left = slots[a]
        right = slots[b]
        if left is None or right is None:
            continue
        merged = merge_texts(left, right, decision.join)
        slots[a] = merged
        slots[b] = None
        applied.append(
            AppliedMerge(
                pair_id=pair.pair_id,
                a_idx=a,
                b_idx=b,
                join=decision.join,
                merged_text=merged,
                source=decision.source,
            )
        )
    return applied


# ---------------------------------------------------------------------------
# Карточка правки и центрированный сниппет
# ---------------------------------------------------------------------------


def build_merge_card(
    pair: WrapPair,
    decision: MergeDecision,
    *,
    hard_wrap: bool = False,
    profile=None,
) -> Any:
    """Сформировать EditItem-совместимую карточку склейки переносов.

    Возвращает :class:`EditItem` (если доступен) либо dict с теми же полями.
    """
    before = pair.left_text + "\n" + pair.right_text
    after = merge_texts(pair.left_text, pair.right_text, decision.join)
    dehyphen = decision.join == "dehyphen"
    span_before = "-\n" if dehyphen else "\n"
    span_after = " " if decision.join == "space" else ""
    extra = {
        "pair_id": pair.pair_id,
        "merge_source": decision.source,
        "hard_wrap": bool(hard_wrap),
    }
    fields = {
        "id": f"wrap_{pair.pair_id}",
        "kind": "ocr",
        "category": "переносы",
        "p_idx": None,
        "before": before,
        "after": after,
        "span_before": span_before,
        "span_after": span_after,
        "decision": "accepted",
        "confidence": "confident",
        "reason": decision.reason,
        "summary": "Склейка переносов",
        "chapter": pair.chapter,
        "group_key": "ocr_wrap",
        "group_label": "Склейка переносов",
        "revertible": False,
        "extra": extra,
    }
    if profile and profile.prompt_language == "en":
        fields.update(category="spacing", reason="Rejoin line break",
                      summary="Rejoin line break", group_label="Line breaks")
    if EditItem is not None:
        try:
            return EditItem(**fields)
        except Exception:  # pragma: no cover - защита от иной версии схемы
            pass
    return fields


def build_centered_snippet(
    left_text: str,
    right_text: str,
    join: str = "space",
    *,
    context: int = 40,
) -> tuple[str, str]:
    """Сниппет «Было → Стало» вокруг точки разрыва.

    Берёт ~35–45 символов до и после разрыва, ставит видимый маркер «↵»,
    а на стороне «Стало» показывает склейку через пробел или без дефиса.
    """
    try:
        ctx = int(context)
    except (TypeError, ValueError):
        ctx = 40
    ctx = max(35, min(45, ctx))

    left = str(left_text or "").rstrip()
    right = str(right_text or "").lstrip()
    left_tail = left[-ctx:] if len(left) > ctx else left
    right_head = right[:ctx] if len(right) > ctx else right
    left_ellipsis = "…" if len(left) > ctx else ""
    right_ellipsis = "…" if len(right) > ctx else ""

    before = f"{left_ellipsis}{left_tail}↵{right_head}{right_ellipsis}"
    if join == "keep_hyphen":
        after = f"{left_ellipsis}{left_tail}{right_head}{right_ellipsis}"
    elif join == "dehyphen":
        merged_left = left_tail[:-1] if left_tail.endswith("-") else left_tail
        after = f"{left_ellipsis}{merged_left}{right_head}{right_ellipsis}"
    else:
        after = f"{left_ellipsis}{left_tail} {right_head}{right_ellipsis}"
    return before, after
