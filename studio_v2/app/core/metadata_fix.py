# -*- coding: utf-8 -*-
"""Исправление названий, авторов и серий (этап 3): чистый Python, без ИИ-клиента и без ввода-вывода.

Здесь только правила: очистка «мусорных» названий из имени файла, проверка ответа ИИ на
выдумывание (название и автор должны подтверждаться текстом книги или именем файла),
выбор предложения и его статуса. Запрос к модели — в ``pipeline.engine``, запись в файл —
в ``formats.fb2_meta``, хранение — в ``library``.
"""

from __future__ import annotations

import difflib
import json
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Iterable

from app.core import library

_NO_AUTHOR = "Без автора"
STATE_APPLIED = "applied"
STATE_REVERTED = "reverted"
METADATA_FIX_VERSION = 1
AUTO_APPLY_CONFIDENCE = 0.8
CLEAN_ONLY_CONFIDENCE = 0.6

_EXT_RE = re.compile(r"\.(?:fb2|epub|zip|txt|docx?|rtf|mobi)$", re.I)
_RELEASE_TAIL_RE = re.compile(
    r"(?:[\s._-]+(?:spcs[\s._-]?me|spcs|fixed|repack|litres|flibusta|royallib|libru|lib[\s._-]ru|ocr))+$",
    re.I,
)
_LEADING_NUM_RE = re.compile(
    r"^(\d{1,3})(?:_+|\.\s+|\s+[-–—]\s+)(?=[А-Яа-яЁёA-Za-z]{2,})"
)
_CHAPTER_WORD_RANGE_RE = re.compile(
    r"(?:[.,]\s*|\s+)гл(?:ав[аы]?)?\.?\s*(\d{1,4})\s*[-–—]\s*(\d{1,4})\s*$",
    re.I,
)
_PAREN_RANGE_RE = re.compile(r"\s*\(\s*(\d{1,4})\s*[-–—]\s*(\d{1,4})\s*\)\s*$")
_DOT_RANGE_RE = re.compile(r"\.\s*(\d{1,4})\s*[-–—]\s*(\d{1,4})\s*$")
_SPACES_RE = re.compile(r"\s+")
_NON_WORD_RE = re.compile(r"[^0-9a-zа-я]+")
_CYR_RE = re.compile(r"[А-Яа-яЁё]")
_CYR_WORD_RE = re.compile(r"^[А-Яа-яЁё]+(?:-[А-Яа-яЁё]+)*$")
_OBLIQUE_CASES = frozenset({"gent", "datv", "accs", "ablt", "loct", "gen2", "loc2"})
_MASC_SURN_ENDINGS = ("ов", "ев", "ёв", "ин", "ын")
_FEMN_SURN_ENDINGS = ("ова", "ева", "ёва", "ина", "ына")
_MORPH = None
_MORPH_TRIED = False

_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ж": "zh", "з": "z",
    "и": "i", "й": "j", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p",
    "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "c", "ч": "ch",
    "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


@dataclass
class CleanResult:
    title: str
    series_no: int | None = None
    changed: bool = False


@dataclass
class Proposal:
    title: str = ""
    first_name: str = ""
    last_name: str = ""
    series: str = ""
    series_no: int | None = None
    confidence: float = 0.0
    method: str = "clean"  # clean | ai
    garbage_original: bool = False
    notes: list[str] = field(default_factory=list)
    # Где подтверждено поле: title/author/series -> "text" | "filename" | "ai" | "clean" | ""
    sources: dict = field(default_factory=dict)

    @property
    def author(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()


def has_cyrillic(text: str) -> bool:
    return bool(_CYR_RE.search(str(text or "")))


def _looks_like_year_range(a: int, b: int) -> bool:
    return 1000 <= a <= 2100 and 1000 <= b <= 2100


def _strip_chapter_range_tail(text: str) -> str:
    """Убирает технический хвост диапазона глав/страниц («. 1-157», «(1-157)», «, гл. 1-157»)."""
    s = str(text or "")
    m = _CHAPTER_WORD_RANGE_RE.search(s)
    if m and s[: m.start()].strip(" .-–—,"):
        return s[: m.start()]
    for rx in (_PAREN_RANGE_RE, _DOT_RANGE_RE):
        m = rx.search(s)
        if m and s[: m.start()].strip(" .-–—,"):
            a, b = int(m.group(1)), int(m.group(2))
            if not _looks_like_year_range(a, b):
                return s[: m.start()]
    return s


def clean_title(raw: str) -> CleanResult:
    """Убирает расширение, подчёркивания, релизные хвосты и диапазоны глав; ведущий номер считает номером в серии."""
    src = str(raw or "").strip()
    s = _EXT_RE.sub("", src)
    series_no: int | None = None
    m = _LEADING_NUM_RE.match(s)
    if m:
        series_no = int(m.group(1))
        s = s[m.end():]
    s = s.replace("_", " ")
    s = _RELEASE_TAIL_RE.sub("", s)
    s = _strip_chapter_range_tail(s)
    s = _SPACES_RE.sub(" ", s).strip(" .-–—")
    return CleanResult(title=s, series_no=series_no, changed=(s != src))


def is_garbage_title(raw: str, stem: str = "") -> bool:
    """«Мусорное» название: пустое, с подчёркиваниями, ведущим номером, релизным хвостом или диапазоном глав."""
    s = str(raw or "").strip()
    if not s:
        return True
    if "_" in s:
        return True
    if _LEADING_NUM_RE.match(s):
        return True
    norm_s = s.replace("_", " ")
    if _RELEASE_TAIL_RE.search(norm_s):
        return True
    if _strip_chapter_range_tail(norm_s) != norm_s:
        return True
    return False


def blank_author(author) -> bool:
    """Автор не указан или это заглушка (Unknown, «Неизвестный автор», «Без автора»)."""
    return library.normalize_author_display(author) == _NO_AUTHOR


def is_abbreviated_author(author) -> bool:
    """Автор записан с инициалами вместо имени («Грошев Н.Г.», «Н. Грошев», «Дж. Роулинг»)."""
    if blank_author(author):
        return False
    from app.core import author_merge
    words = author_merge.parse_name(str(author or ""))
    if not words:
        return False
    full_words = [w for w in words if len(w) > 1]
    short_words = [w for w in words if len(w) == 1]
    return len(full_words) == 1 and len(short_words) >= 1


def _get_morph():
    global _MORPH, _MORPH_TRIED
    if not _MORPH_TRIED:
        _MORPH_TRIED = True
        try:
            import pymorphy3
            _MORPH = pymorphy3.MorphAnalyzer()
        except Exception:
            _MORPH = None
    return _MORPH


def _match_case(orig: str, repl: str) -> str:
    if not orig or not repl:
        return repl
    if "-" in orig and "-" in repl:
        op = orig.split("-")
        rp = repl.split("-")
        if len(op) == len(rp):
            return "-".join(_match_case(a, b) for a, b in zip(op, rp))
    if orig.isupper() and len(orig) > 1:
        return repl.upper()
    if orig[0].isupper():
        return repl[0].upper() + repl[1:]
    return repl


def _is_cyr_word(s: str) -> bool:
    return bool(s) and len(s) >= 2 and bool(_CYR_WORD_RE.match(s))


def _first_nomn_genders(parses) -> set[str]:
    name_parses = [p for p in parses if "Name" in p.tag and p.score >= 0.05]
    pool = name_parses if name_parses else [p for p in parses if p.tag.POS == "NOUN" and p.score >= 0.05]
    out: set[str] = set()
    for p in pool:
        if "nomn" in p.tag and ("sing" in p.tag or "Fixd" in p.tag):
            if "Fixd" in p.tag or p.tag.gender is None:
                out.add("any")
            else:
                out.add(p.tag.gender)
    return out


def _last_nomn_genders(word: str, parses) -> set[str]:
    low = word.lower()
    out: set[str] = set()
    for p in parses:
        if p.score < 0.005:
            continue
        if "Fixd" in p.tag and p.tag.POS in ("NOUN", "ADJF"):
            out.add("any")
            continue
        if "nomn" in p.tag and "sing" in p.tag:
            if "Surn" in p.tag or p.tag.POS in ("NOUN", "ADJF"):
                g = p.tag.gender
                out.add(g if g in ("masc", "femn") else "any")
    if len(low) >= 4 and low.endswith(_MASC_SURN_ENDINGS):
        out.add("masc")
    if len(low) >= 5 and low.endswith(_FEMN_SURN_ENDINGS):
        out.add("femn")
    return out


def _genders_compatible(g1: set[str], g2: set[str]) -> bool:
    if not g1 or not g2:
        return False
    if "any" in g1 or "any" in g2:
        return True
    return bool(g1 & g2)


def _best_oblique_first(parses, target_gender: str | None = None, target_case: str | None = None):
    def _ok(p) -> bool:
        if "sing" not in p.tag or p.tag.case not in _OBLIQUE_CASES:
            return False
        if target_gender is not None and p.tag.gender != target_gender:
            return False
        if target_case is not None and p.tag.case != target_case:
            return False
        return True

    cands = [p for p in parses if "Name" in p.tag and _ok(p)]
    if not cands:
        cands = [p for p in parses if p.tag.POS == "NOUN" and _ok(p)]
    return max(cands, key=lambda p: p.score) if cands else None


def _best_oblique_last(parses, target_gender: str | None = None, target_case: str | None = None):
    def _ok(p) -> bool:
        if "sing" not in p.tag or p.tag.case not in _OBLIQUE_CASES:
            return False
        if target_gender is not None and p.tag.gender != target_gender:
            return False
        if target_case is not None and p.tag.case != target_case:
            return False
        return True

    cands = [p for p in parses if "Surn" in p.tag and _ok(p)]
    if not cands:
        cands = [p for p in parses if p.tag.POS in ("NOUN", "ADJF") and _ok(p)]
    return max(cands, key=lambda p: p.score) if cands else None


def _inflect_nomn(p, gender: str | None) -> str | None:
    if p is None:
        return None
    if gender in ("masc", "femn"):
        inf = p.inflect({"nomn", "sing", gender})
        if inf is not None:
            return inf.word
    inf = p.inflect({"nomn", "sing"})
    if inf is not None:
        return inf.word
    return p.normal_form


def _inflect_middle_nomn(middle: str, gender: str | None) -> str:
    morph = _get_morph()
    if morph is None or not middle:
        return middle
    parts = [p for p in str(middle).split() if p]
    out: list[str] = []
    for part in parts:
        if not _is_cyr_word(part):
            out.append(part)
            continue
        parses = morph.parse(part)
        # Если уже есть именительный падеж подходящего рода — не трогаем
        has_nomn = any(
            "nomn" in p.tag and "sing" in p.tag and (gender is None or p.tag.gender == gender or "Fixd" in p.tag)
            for p in parses if p.score >= 0.05
        )
        if has_nomn:
            out.append(part)
            continue
        cands = [
            p for p in parses
            if ("Patr" in p.tag or p.tag.POS == "NOUN")
            and "sing" in p.tag
            and p.tag.case in _OBLIQUE_CASES
            and (gender is None or p.tag.gender == gender)
        ]
        if not cands:
            out.append(part)
            continue
        best = max(cands, key=lambda p: p.score)
        inf = _inflect_nomn(best, gender)
        out.append(_match_case(part, inf) if inf else part)
    return " ".join(out)


def normalize_author_nominative(first_name: str, last_name: str) -> tuple[str, str]:
    """Приводит русское имя/фамилию из косвенного падежа («Николая Грошев», «Анны Грошевой»)
    в именительный, не ломая корректные имена («Илья», «Никита», «Александра Маринина»,
    «Анна Грошева», «Ник Перумов», «Макс Фрай», «Александр Дюма»).
    """
    fn_raw = str(first_name or "").strip()
    ln = str(last_name or "").strip()
    fn_parts = [p for p in fn_raw.split() if p]
    if len(fn_parts) > 1:
        fn = fn_parts[0]
        middle = " ".join(fn_parts[1:])
    else:
        fn = fn_raw
        middle = ""

    def _ret(new_fn: str, new_ln: str) -> tuple[str, str]:
        if not middle:
            return new_fn, new_ln
        morph_loc = _get_morph()
        det_gender: str | None = None
        if morph_loc is not None and _is_cyr_word(new_fn):
            g_set = _first_nomn_genders(morph_loc.parse(new_fn))
            if "masc" in g_set and "femn" not in g_set:
                det_gender = "masc"
            elif "femn" in g_set and "masc" not in g_set:
                det_gender = "femn"
        new_mid = _inflect_middle_nomn(middle, det_gender)
        return f"{new_fn} {new_mid}".strip(), new_ln

    morph = _get_morph()
    if morph is None:
        return _ret(fn, ln)
    fn_ok = _is_cyr_word(fn)
    ln_ok = _is_cyr_word(ln)
    if not fn_ok and not ln_ok:
        return _ret(fn, ln)

    f_parses = morph.parse(fn) if fn_ok else []
    l_parses = morph.parse(ln) if ln_ok else []
    f_nomn = _first_nomn_genders(f_parses) if fn_ok else set()
    l_nomn = _last_nomn_genders(ln, l_parses) if ln_ok else set()

    if fn_ok and ln_ok:
        if _genders_compatible(f_nomn, l_nomn):
            return _ret(fn, ln)

        if not f_nomn:
            obl_f = None
            for g in ("masc", "femn"):
                if g in l_nomn:
                    obl_f = _best_oblique_first(f_parses, g)
                    if obl_f is not None:
                        break
            if obl_f is None:
                obl_f = _best_oblique_first(f_parses)
            if obl_f is None:
                return _ret(fn, ln)
            g = obl_f.tag.gender if obl_f.tag.gender in ("masc", "femn") else None
            new_fn_raw = _inflect_nomn(obl_f, g)
            new_fn = _match_case(fn, new_fn_raw) if new_fn_raw else fn
            new_ln = ln
            if (g and g not in l_nomn and "any" not in l_nomn) or not l_nomn:
                obl_l = _best_oblique_last(l_parses, g)
                new_ln_raw = _inflect_nomn(obl_l, g)
                if new_ln_raw:
                    new_ln = _match_case(ln, new_ln_raw)
            return _ret(new_fn, new_ln)

        # Имя допускает именительный падеж, но по роду не согласуется с фамилией:
        # 1) «Александра Пушкин» -> имя в косвенном падеже муж. рода, фамилия уже в nomn masc.
        for g in ("masc", "femn"):
            if g in l_nomn and g not in f_nomn:
                obl_f = _best_oblique_first(f_parses, g)
                if obl_f is not None and "Name" in obl_f.tag:
                    new_fn_raw = _inflect_nomn(obl_f, g)
                    if new_fn_raw:
                        return _ret(_match_case(fn, new_fn_raw), ln)

        # 2) «Николай Грошева» / «Анна Грошевой» -> имя в nomn, правим фамилию под род имени.
        for g in ("masc", "femn"):
            if g in f_nomn:
                obl_l = _best_oblique_last(l_parses, g)
                if obl_l is not None:
                    new_ln_raw = _inflect_nomn(obl_l, g)
                    if new_ln_raw:
                        return _ret(fn, _match_case(ln, new_ln_raw))

        # 3) Фамилия вообще не имеет nomn («Александра Глуховского», «Георгия Глуховского»):
        #    ищем общий косвенный (падеж, род) для имени и фамилии.
        if not l_nomn:
            best_pair = None
            best_score = -1.0
            for g in ("masc", "femn"):
                for case in _OBLIQUE_CASES:
                    obl_f = _best_oblique_first(f_parses, g, case)
                    obl_l = _best_oblique_last(l_parses, g, case)
                    if obl_f is not None and obl_l is not None:
                        sc = obl_f.score + obl_l.score
                        if sc > best_score:
                            best_score = sc
                            best_pair = (obl_f, obl_l, g)
            if best_pair is not None:
                obl_f, obl_l, g = best_pair
                new_fn_raw = _inflect_nomn(obl_f, g)
                new_ln_raw = _inflect_nomn(obl_l, g)
                return _ret(
                    _match_case(fn, new_fn_raw) if new_fn_raw else fn,
                    _match_case(ln, new_ln_raw) if new_ln_raw else ln,
                )
        return _ret(fn, ln)

    if fn_ok and not f_nomn:
        obl_f = _best_oblique_first(f_parses)
        if obl_f is not None and "Name" in obl_f.tag:
            g = obl_f.tag.gender if obl_f.tag.gender in ("masc", "femn") else None
            new_fn_raw = _inflect_nomn(obl_f, g)
            if new_fn_raw:
                return _ret(_match_case(fn, new_fn_raw), ln)
    if ln_ok and not l_nomn:
        obl_l = _best_oblique_last(l_parses)
        if obl_l is not None and "Surn" in obl_l.tag:
            g = obl_l.tag.gender if obl_l.tag.gender in ("masc", "femn") else None
            new_ln_raw = _inflect_nomn(obl_l, g)
            if new_ln_raw:
                return _ret(fn, _match_case(ln, new_ln_raw))
    return _ret(fn, ln)


def normalize_name_words(words: list[str]) -> list[str]:
    """Нормализует список полных слов имени автора (в любом порядке: Имя Фамилия или Фамилия Имя)."""
    if len(words) < 2 or any(len(w) <= 1 for w in words):
        return list(words)
    if len(words) == 2:
        a, b = words[0], words[1]
        morph = _get_morph()
        if morph is not None and _is_cyr_word(a) and _is_cyr_word(b):
            pa = morph.parse(a)
            pb = morph.parse(b)
            a_is_surn = any("Surn" in p.tag and p.score >= 0.005 for p in pa) and not any(
                "Name" in p.tag and p.score >= 0.05 for p in pa
            )
            b_is_name = any("Name" in p.tag and p.score >= 0.05 for p in pb)
            if a_is_surn and b_is_name:
                nb, na = normalize_author_nominative(b, a)
                return [na, nb]
        na, nb = normalize_author_nominative(a, b)
        return [na, nb]
    if len(words) == 3:
        na, nb = normalize_author_nominative(f"{words[0]} {words[1]}", words[2])
        parts = na.split()
        if len(parts) == 2:
            return [parts[0], parts[1], nb]
    return list(words)


def has_oblique_author(author) -> bool:
    """Автор записан в косвенном падеже («Николая Грошев», «Николая Грошева», «Анны Грошевой»)."""
    if blank_author(author) or is_abbreviated_author(author):
        return False
    first, _middle, last = split_author(str(author or "").strip())
    if not (first or last):
        return False
    nf, nl = normalize_author_nominative(first, last)
    return (nf, nl) != (first, last)


def is_suspect(title: str, author: str, stem: str = "") -> bool:
    """Нужна ли книге проверка метаданных (для кнопки «Исправить названия» и диалога сохранения)."""
    return (
        is_garbage_title(title, stem)
        or blank_author(author)
        or is_abbreviated_author(author)
        or has_oblique_author(author)
    )


def _norm(text: str) -> str:
    s = str(text or "").lower().replace("ё", "е")
    return _SPACES_RE.sub(" ", _NON_WORD_RE.sub(" ", s)).strip()


def translit(text: str) -> str:
    out = []
    for ch in _norm(text):
        out.append(_TRANSLIT.get(ch, ch))
    return "".join(out)


def _tokens(text: str) -> list[str]:
    return [t for t in _norm(text).split(" ") if t]


def _fuzzy_in(token: str, pool: list[str], ratio: float = 0.8) -> bool:
    for cand in pool:
        if cand == token:
            return True
        if len(token) >= 4 and len(cand) >= 4 and difflib.SequenceMatcher(None, token, cand).ratio() >= ratio:
            return True
    return False


def _prefix_in(stem: str, pool: list[str]) -> bool:
    return any(t.startswith(stem) for t in pool)


def title_source(title: str, sample: str, filename_text: str) -> str:
    """Где подтверждается название: ``text`` / ``filename`` / пустая строка (не подтверждено)."""
    nt = _norm(title)
    if not nt:
        return ""
    sample_norm = _norm(sample)
    if nt in sample_norm:
        return "text"
    toks = [t for t in nt.split(" ") if len(t) >= 3]
    sample_toks = sample_norm.split(" ") if sample_norm else []
    if toks and sample_toks:
        hit = sum(1 for t in toks if _prefix_in(t[: max(3, len(t) - 2)], sample_toks))
        if hit / len(toks) >= 0.8:
            return "text"
    file_norm = _norm(filename_text)
    if nt in file_norm:
        return "filename"
    file_toks = file_norm.split(" ") if file_norm else []
    if toks and file_toks:
        tl = [translit(t) for t in toks]
        hit = sum(1 for t in tl if t and (_fuzzy_in(t, file_toks) or t in file_norm))
        if hit / len(tl) >= 0.7:
            return "filename"
    return ""


def author_source(
    first_name: str,
    last_name: str,
    sample: str,
    filename_text: str,
    extra_authors: Iterable[str] = (),
) -> str:
    """Подтверждена ли фамилия автора текстом книги, именем файла или внешним источником."""
    last = _norm(last_name)
    if not last:
        return ""
    stem = last[: max(4, len(last) - 2)] if len(last) >= 5 else last
    if _prefix_in(stem, _tokens(sample)):
        return "text"
    file_toks = _tokens(filename_text)
    if _prefix_in(stem, file_toks):
        return "filename"
    lt = translit(last)
    if lt and _fuzzy_in(lt, file_toks, ratio=0.75):
        return "filename"
    first = _norm(first_name)
    for ext in extra_authors or ():
        ext_s = str(ext or "").strip()
        if not ext_s or blank_author(ext_s):
            continue
        ext_toks = _tokens(ext_s)
        if _prefix_in(stem, ext_toks):
            if not first or not ext_toks or any(t.startswith(first[0]) for t in ext_toks):
                return "external"
    return ""


def _clamp_conf(value) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.0
    if v != v:  # NaN
        return 0.0
    return max(0.0, min(1.0, v))


def _clean_str(value, limit: int = 200) -> str:
    if not isinstance(value, str):
        return ""
    s = _SPACES_RE.sub(" ", value.replace("\x00", "")).strip()
    return s[:limit]


def validate_ai_result(
    data,
    *,
    sample: str,
    filename_text: str,
    extra_authors: Iterable[str] = (),
) -> dict | None:
    """Жёсткая проверка JSON модели. Неподтверждённые поля отбрасываются; ``None``, если пользы нет."""
    if not isinstance(data, dict):
        return None
    out = {
        "title": _clean_str(data.get("title")),
        "first_name": _clean_str(data.get("first_name"), 80),
        "last_name": _clean_str(data.get("last_name"), 80),
        "series": _clean_str(data.get("series")),
        "series_no": None,
        "confidence": _clamp_conf(data.get("confidence")),
        "title_source": "",
        "author_source": "",
        "dropped": [],
    }
    if out["title"]:
        out["title_source"] = title_source(out["title"], sample, filename_text)
        if not out["title_source"]:
            out["dropped"].append("title")
            out["title"] = ""
    if out["first_name"] or out["last_name"]:
        out["first_name"], out["last_name"] = normalize_author_nominative(
            out["first_name"], out["last_name"]
        )
        out["author_source"] = author_source(
            out["first_name"], out["last_name"], sample, filename_text, extra_authors=extra_authors
        )
        if not out["author_source"]:
            out["dropped"].append("author")
            out["first_name"] = out["last_name"] = ""
    if out["series"]:
        if title_source(out["series"], sample, filename_text):
            try:
                n = int(data.get("series_no"))
                if 1 <= n <= 999:
                    out["series_no"] = n
            except (TypeError, ValueError):
                pass
        else:
            out["dropped"].append("series")
            out["series"] = ""
    if not (out["title"] or out["first_name"] or out["last_name"] or out["series"]):
        return None
    return out


def author_matches_existing(current_author: str, candidate_author: str) -> bool:
    """Проверяет, что кандидат-автор может уточнить текущего (пустого, с инициалами или в косвенном падеже).

    Для сокращённого автора («Грошев Н.Г.») требуется совпадение фамилии и инициала с кандидатом;
    для автора в косвенном падеже («Николая Грошев») — совпадение с нормализованной формой.
    """
    cand = str(candidate_author or "").strip()
    if not cand or blank_author(cand) or is_abbreviated_author(cand):
        return False
    if blank_author(current_author):
        return True
    from app.core import author_merge
    if is_abbreviated_author(current_author):
        ca = author_merge._candidates(current_author)
        cb = author_merge._candidates(cand)
        matched = any(sa == sb and ia == ib for sa, ia, _ in ca for sb, ib, _ in cb)
        return matched and not author_merge.names_conflict(current_author, cand)
    if has_oblique_author(current_author):
        cf, _cm, cl = split_author(str(current_author or "").strip())
        nf, nl = normalize_author_nominative(cf, cl)
        cur_norm = f"{nf} {nl}".strip()
        sk_cur = author_merge.safe_key(cur_norm)
        sk_cand = author_merge.safe_key(cand)
        if sk_cur and sk_cand and sk_cur == sk_cand:
            return True
        ca = author_merge._candidates(cur_norm)
        cb = author_merge._candidates(cand)
        matched = any(sa == sb and fa and fb and fa == fb for sa, _, fa in ca for sb, _, fb in cb)
        return matched and not author_merge.names_conflict(cur_norm, cand)
    return False


_author_compatible = author_matches_existing


def build_proposal(
    *,
    current_title: str,
    current_author: str,
    stem: str,
    ai: dict | None = None,
    library_author: str = "",
    web_author: str = "",
) -> Proposal | None:
    """Собирает предложение из очистки, библиотеки, веб-поиска и (необязательно) проверенного ответа ИИ.

    ``None`` — менять нечего. Автор предлагается, когда текущего нет, он записан с инициалами
    («Грошев Н.Г.») или в косвенном падеже («Николая Грошев»).
    """
    garbage = is_garbage_title(current_title, stem)
    base_title = current_title if str(current_title or "").strip() else stem
    cleaned = clean_title(base_title)
    prop = Proposal(garbage_original=garbage, series_no=cleaned.series_no)
    prop.title = cleaned.title
    prop.confidence = CLEAN_ONLY_CONFIDENCE
    if cleaned.changed:
        prop.sources["title"] = "filename"

    cur_author_s = str(current_author or "").strip()
    can_fix_author = (
        blank_author(cur_author_s)
        or is_abbreviated_author(cur_author_s)
        or has_oblique_author(cur_author_s)
    )

    if ai:
        prop.method = "ai"
        prop.confidence = float(ai.get("confidence") or 0.0)
        if ai.get("title"):
            ai_title = str(ai["title"])
            if is_garbage_title(ai_title):
                cleaned_ai = clean_title(ai_title)
                if cleaned_ai.title:
                    ai_title = cleaned_ai.title
            prop.title = ai_title
            prop.sources["title"] = str(ai.get("title_source") or "ai")
        if can_fix_author:
            ai_fn, ai_ln = normalize_author_nominative(
                str(ai.get("first_name") or ""), str(ai.get("last_name") or "")
            )
            ai_author = f"{ai_fn} {ai_ln}".strip()
            if ai_author and ai_author != cur_author_s and _author_compatible(cur_author_s, ai_author):
                prop.first_name = ai_fn
                prop.last_name = ai_ln
                prop.sources["author"] = str(ai.get("author_source") or "ai")
        if ai.get("series"):
            prop.series = str(ai["series"])
            prop.sources["series"] = "ai"
            if ai.get("series_no"):
                prop.series_no = int(ai["series_no"])
        if ai.get("dropped"):
            prop.notes.append("Не подтверждено текстом и отброшено: " + ", ".join(ai["dropped"]))

    if not prop.author and can_fix_author and str(library_author or "").strip():
        lib_raw = str(library_author).strip()
        if _author_compatible(cur_author_s, lib_raw):
            l_fn, l_mn, l_ln = split_author(lib_raw)
            l_fn, l_ln = normalize_author_nominative(l_fn, l_ln)
            first_part = f"{l_fn} {l_mn}".strip() if l_mn else l_fn
            lib_norm = f"{first_part} {l_ln}".strip()
            if lib_norm and lib_norm != cur_author_s:
                prop.first_name = first_part
                prop.last_name = l_ln
                prop.sources["author"] = "library"

    if not prop.author and can_fix_author and str(web_author or "").strip():
        web_raw = str(web_author).strip()
        if _author_compatible(cur_author_s, web_raw):
            w_fn, w_mn, w_ln = split_author(web_raw)
            w_fn, w_ln = normalize_author_nominative(w_fn, w_ln)
            first_part = f"{w_fn} {w_mn}".strip() if w_mn else w_fn
            web_norm = f"{first_part} {w_ln}".strip()
            if web_norm and web_norm != cur_author_s:
                prop.first_name = first_part
                prop.last_name = w_ln
                prop.sources["author"] = "web"

    if not prop.author and has_oblique_author(cur_author_s):
        c_fn, c_mn, c_ln = split_author(cur_author_s)
        n_fn, n_ln = normalize_author_nominative(c_fn, c_ln)
        if (n_fn, n_ln) != (c_fn, c_ln):
            prop.first_name = f"{n_fn} {c_mn}".strip() if c_mn else n_fn
            prop.last_name = n_ln
            prop.sources["author"] = "clean"

    if not prop.series:
        prop.series_no = None  # номер без серии не храним
    same_title = _norm(prop.title) == _norm(current_title) and prop.title == str(current_title or "").strip()
    if (same_title or not prop.title) and not prop.author and not prop.series:
        return None
    if not prop.title:
        prop.title = str(current_title or "").strip()
    return prop


_PART_TAIL_RE = re.compile(
    r"(?:[.,:;\s-]+(?:часть|ч\.?|книга|кн\.?|том|т\.?|chast|kniga|tom|part|book|vol\.?)\s*\d+|[\s._-]+\(\s*\d+\s*\)|[\s._-]+\d{1,3})\s*$",
    re.I,
)
_DIGITS_RE = re.compile(r"\d+")
_WEB_USER_AGENT = "FB2RepairStudio/2.10 (+https://github.com)"


def _title_series_base(text: str) -> str:
    """База названия без номера части/тома («Новый вектор. Часть 2» -> «новый вектор»)."""
    s = clean_title(text).title
    for _ in range(2):
        stripped = _PART_TAIL_RE.sub("", s).strip(" .-–—:,;")
        if not stripped or stripped == s:
            break
        s = stripped
    return _norm(s)


def find_library_author_for_book(
    entries: Iterable[dict],
    *,
    title: str = "",
    series: str = "",
    stem: str = "",
    exclude_id: str = "",
) -> str:
    """Ищет однозначного автора в библиотеке по совпадению серии или основы названия («Новый вектор. Часть 1/2»)."""
    series_norm = _norm(series)
    series_tl = translit(series_norm) if series_norm else ""
    bases: set[str] = set()
    for raw_t in (title, stem):
        b = _title_series_base(raw_t)
        if b and (len(b.split()) >= 2 or len(b) >= 6):
            bases.add(b)
            tl = translit(b)
            if tl:
                bases.add(tl)
    if not series_norm and not bases:
        return ""

    matched: set[str] = set()
    for e in entries or ():
        if not isinstance(e, dict):
            continue
        eid = str(e.get("id") or "")
        if exclude_id and eid == exclude_id:
            continue
        raw_author = str(e.get("author") or e.get("author_display") or "").strip()
        if blank_author(raw_author) or is_abbreviated_author(raw_author):
            continue
        e_series = _norm(str(e.get("series") or ""))
        e_series_tl = translit(e_series) if e_series else ""
        e_base = _title_series_base(str(e.get("title") or ""))
        e_base_tl = translit(e_base) if e_base else ""

        hit = False
        if series_norm and e_series and (series_norm == e_series or (series_tl and series_tl == e_series_tl)):
            hit = True
        elif bases and ((e_base and e_base in bases) or (e_base_tl and e_base_tl in bases) or (e_series and e_series in bases) or (e_series_tl and e_series_tl in bases)):
            hit = True
        if hit:
            fn, mn, ln = split_author(raw_author)
            n_fn, n_ln = normalize_author_nominative(f"{fn} {mn}".strip() if mn else fn, ln)
            norm_auth = f"{n_fn} {n_ln}".strip()
            if norm_auth and not blank_author(norm_auth):
                matched.add(norm_auth)
    return next(iter(matched)) if len(matched) == 1 else ""


def _web_title_matches(query_title: str, cand_title: str) -> bool:
    nq = _norm(query_title)
    nc = _norm(cand_title)
    if not nq or not nc:
        return False
    if nq == nc:
        return True
    q_nums = _DIGITS_RE.findall(nq)
    c_nums = _DIGITS_RE.findall(nc)
    if q_nums and c_nums and q_nums != c_nums:
        return False
    if len(nq) >= 5 and len(nc) >= 5:
        ratio = difflib.SequenceMatcher(None, nq, nc).ratio()
        if ratio >= 0.88:
            return True
    return False


def _fetch_json(url: str, *, timeout: float = 2.5) -> dict | list | None:
    req = urllib.request.Request(url, headers={"User-Agent": _WEB_USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read().decode("utf-8", errors="replace")
    return json.loads(data)


def _normalize_web_author(raw_author: str) -> tuple[str, str, str]:
    s = _clean_str(raw_author, 120)
    if not s or blank_author(s):
        return "", "", ""
    fn, mn, ln = split_author(s)
    if not ln:
        return "", "", ""
    n_fn, n_ln = normalize_author_nominative(f"{fn} {mn}".strip() if mn else fn, ln)
    full = f"{n_fn} {n_ln}".strip()
    if blank_author(full) or is_abbreviated_author(full):
        return "", "", ""
    return full, n_fn, n_ln


def lookup_book_web(title: str, *, timeout: float = 2.5) -> list[dict]:
    """Ищет книгу по названию в публичных каталогах (FantLab, OpenLibrary, Google Books).

    Безопасный офлайн-фоллбэк: при любой сетевой ошибке возвращает пустой список.
    """
    q = _clean_str(title, 160)
    if len(_norm(q)) < 3:
        return []
    encoded = urllib.parse.quote(q)
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def _add(cand_title: str, raw_author: str, source: str) -> None:
        if not _web_title_matches(q, cand_title):
            return
        full, fn, ln = _normalize_web_author(raw_author)
        if not full:
            return
        key = (_norm(cand_title), _norm(full))
        if key in seen:
            return
        seen.add(key)
        out.append({"title": cand_title.strip(), "author": full, "first_name": fn, "last_name": ln, "source": source})

    # 1. FantLab (русская фантастика и современная проза)
    try:
        data = _fetch_json(f"https://api.fantlab.ru/search-works.json?q={encoded}", timeout=timeout)
        for m in (data.get("matches") or [])[:10] if isinstance(data, dict) else ():
            if not isinstance(m, dict):
                continue
            ct = str(m.get("rusname") or m.get("name") or "").strip()
            au = str(m.get("autor_rusname") or m.get("autor1_rusname") or m.get("all_autor_name") or "").strip()
            if ct and au:
                _add(ct, au, "fantlab")
    except Exception:
        pass

    # 2. OpenLibrary
    try:
        data = _fetch_json(f"https://openlibrary.org/search.json?title={encoded}&limit=5", timeout=timeout)
        for doc in (data.get("docs") or [])[:5] if isinstance(data, dict) else ():
            if not isinstance(doc, dict):
                continue
            ct = str(doc.get("title") or "").strip()
            authors = doc.get("author_name") or []
            if ct and isinstance(authors, list) and authors:
                _add(ct, str(authors[0] or ""), "openlibrary")
    except Exception:
        pass

    # 3. Google Books (резерв, если первые два не дали результата)
    if not out:
        try:
            q_intitle = urllib.parse.quote(f"intitle:{q}")
            data = _fetch_json(f"https://www.googleapis.com/books/v1/volumes?q={q_intitle}&maxResults=5", timeout=timeout)
            for item in (data.get("items") or [])[:5] if isinstance(data, dict) else ():
                vi = item.get("volumeInfo") if isinstance(item, dict) else None
                if not isinstance(vi, dict):
                    continue
                ct = str(vi.get("title") or "").strip()
                authors = vi.get("authors") or []
                if ct and isinstance(authors, list) and authors:
                    _add(ct, str(authors[0] or ""), "google_books")
        except Exception:
            pass

    return out


def best_web_author(title: str, *, timeout: float = 2.5) -> tuple[str, str]:
    """Возвращает ``(first_name, last_name)`` из веб-поиска, если автор найден однозначно."""
    hits = lookup_book_web(title, timeout=timeout)
    if not hits:
        return "", ""
    authors = {(h["first_name"], h["last_name"]) for h in hits if h.get("last_name")}
    if len(authors) == 1:
        return next(iter(authors))
    # Если есть точное совпадение названия — берём его, если все точные согласны
    nq = _norm(title)
    exact = {(h["first_name"], h["last_name"]) for h in hits if _norm(h["title"]) == nq and h.get("last_name")}
    if len(exact) == 1:
        return next(iter(exact))
    return "", ""


# -- Веб-поиск: автор по выдаче поисковика ---------------------------------------------------------

_NAME_WORD = r"[А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?"
_NAME_RE = rf"({_NAME_WORD}(?:\s+{_NAME_WORD}){{1,2}})"
_PATRONYMIC_ENDINGS = ("ович", "евич", "ьич", "овна", "евна", "ична")
_NAME_STOP_WORDS = frozenset(
    "читать онлайн книга книги автор авторы скачать бесплатно роман рассказ повесть рецензии рецензия "
    "отзывы цитаты серия цикл часть том аудиокнига описание произведение читайте купить полностью "
    "электронная библиотека сайт fb2 epub".split()
)
WEB_MIN_VOTES = 2


def _title_pattern(title: str) -> str:
    words = re.findall(r"[0-9A-Za-zА-Яа-яЁё]+", str(title or ""))
    return r"\W+".join(re.escape(w) for w in words)


def _name_from_words(words: list[str], title_tokens: set[str]) -> tuple[str, str] | None:
    """Слова имени из выдачи -> ``(имя, фамилия)``; ``None``, если это не похоже на имя автора."""
    words = list(words)
    while words and words[-1].lower().replace("ё", "е") in title_tokens:
        words.pop()
    while words and words[0].lower().replace("ё", "е") in title_tokens:
        words.pop(0)
    if len(words) == 3 and words[1].lower().endswith(_PATRONYMIC_ENDINGS):
        words = [words[0], words[2]]
    if len(words) != 2:
        return None
    for w in words:
        low = w.lower().replace("ё", "е")
        if low in _NAME_STOP_WORDS or low in title_tokens or len(w) < 2:
            return None
    return words[0], words[1]


def authors_from_web_results(results: Iterable[dict], title: str) -> list[tuple[str, str, int]]:
    """Авторы, названные в выдаче рядом с названием книги: ``[(имя, фамилия, голосов)]``, больше голосов — раньше.

    Голос — одна страница выдачи, где имя стоит рядом с названием («Название — Имя Фамилия»,
    «Имя Фамилия: Название», «Название (Имя Фамилия)», «автор Имя Фамилия»). Одна страница даёт
    не больше одного голоса за человека, поэтому случайный разбор не перевешивает общее мнение.
    """
    tp = _title_pattern(title)
    if not tp:
        return []
    title_tokens = {t for t in _norm(title).split(" ") if t}
    sep = r"[-–—:|]"
    patterns = (
        re.compile(rf"{_NAME_RE}\s*{sep}\s*[«\"“]?\s*{tp}"),
        re.compile(rf"{tp}[»\"”]?\s*(?:{sep}|\()\s*(?:[Аа]втор:?\s*)?{_NAME_RE}"),
        re.compile(rf"[Аа]вторы?:?\s+{_NAME_RE}"),
    )
    votes: dict[tuple[str, str], dict] = {}
    for res in results or ():
        if not isinstance(res, dict):
            continue
        texts = [str(res.get("title") or ""), str(res.get("snippet") or "")]
        texts.append(" ".join(t for t in texts if t))
        found: dict[tuple[str, str], tuple[str, str]] = {}
        for text in texts:
            for pat in patterns:
                for m in pat.finditer(text):
                    name = _name_from_words(m.group(m.lastindex).split(), title_tokens)
                    if name is None:
                        continue
                    first, last = normalize_author_nominative(*name)
                    key = (_norm(last), _norm(first)[:1])
                    if key[0]:
                        found.setdefault(key, (first, last))
        for key, name in found.items():
            slot = votes.setdefault(key, {"n": 0, "names": {}})
            slot["n"] += 1
            slot["names"][name] = slot["names"].get(name, 0) + 1
    ranked = sorted(votes.values(), key=lambda s: -s["n"])
    out = []
    for slot in ranked:
        first, last = max(slot["names"].items(), key=lambda kv: kv[1])[0]
        out.append((first, last, slot["n"]))
    return out


def author_from_web_results(results: Iterable[dict], title: str) -> str:
    """Однозначный автор по выдаче («Имя Фамилия») или пустая строка, если голоса не сошлись."""
    ranked = authors_from_web_results(results, title)
    if not ranked:
        return ""
    first, last, n = ranked[0]
    second = ranked[1][2] if len(ranked) > 1 else 0
    if n < WEB_MIN_VOTES or n <= second * 2 - 1:
        return ""
    return f"{first} {last}".strip()


def web_evidence_text(results: Iterable[dict], limit: int = 3000) -> str:
    """Выдача поисковика одним текстом: на нём проверяется, не выдумал ли ИИ автора."""
    parts = []
    for res in results or ():
        if isinstance(res, dict):
            line = f"{res.get('title') or ''}. {res.get('snippet') or ''}".strip(" .")
            if line:
                parts.append(line)
    return "\n".join(parts)[:limit]


def web_search_queries(title: str, author: str = "", stem: str = "") -> list[str]:
    """Запросы к поисковику по порядку: сначала только название, затем с тем, что известно об авторе."""
    t = clean_title(title or stem).title.strip()
    if len(_norm(t)) < 3:
        return []
    queries = [f"{t} книга автор"]
    a = str(author or "").strip()
    if a and not blank_author(a):
        queries.append(f"{t} {a}")
    return queries


def author_confirmed_by_sources(data, sources: Iterable[dict]) -> tuple[str, str]:
    """Принимает автора от ИИ с веб-поиском только если его фамилия и имя есть на найденных страницах.

    Возвращает ``(«Имя Фамилия», статус)``; статус ``confirmed`` (страницы подтверждают), ``trusted``
    (страниц нет, но модель очень уверена и назвала источник) или пустая строка, если автора нет.
    """
    if not isinstance(data, dict):
        return "", ""
    first, last = normalize_author_nominative(_clean_str(data.get("first_name"), 80), _clean_str(data.get("last_name"), 80))
    full = f"{first} {last}".strip()
    if not last or blank_author(full) or is_abbreviated_author(full):
        return "", ""
    evidence = _norm(web_evidence_text(sources, limit=60000))
    tokens = evidence.split(" ") if evidence else []
    if tokens:
        last_n = _norm(last)
        stem_l = last_n[: max(4, len(last_n) - 2)] if len(last_n) >= 5 else last_n
        first_n = _norm(first).split(" ")[0] if first else ""
        stem_f = first_n[: max(3, len(first_n) - 2)] if len(first_n) >= 4 else first_n
        if _prefix_in(stem_l, tokens) and (not stem_f or _prefix_in(stem_f, tokens)):
            return full, "confirmed"
        return "", ""
    if _clamp_conf(data.get("confidence")) >= 0.85 and _clean_str(data.get("source_url")):
        return full, "trusted"
    return "", ""


def resolve_author_via_web(
    title: str,
    author: str = "",
    stem: str = "",
    *,
    search=None,
    catalog=None,
    llm_web=None,
) -> tuple[str, str]:
    """Ищет автора книги в интернете: поисковик → каталоги → ИИ с веб-поиском. ``(«Имя Фамилия», источник)``.

    Каждый шаг необязателен и при сбое сети просто ничего не находит. ``search``, ``catalog`` и
    ``llm_web`` подменяются в тестах; ``llm_web(title, author) -> «Имя Фамилия»`` вызывается последним.
    """
    eff_title = clean_title(title or stem).title.strip()
    if len(_norm(eff_title)) < 3:
        return "", ""
    if search is None:
        from app.core import web_search

        search = web_search.search_web
    for query in web_search_queries(title, author, stem):
        name = author_from_web_results(search(query) or (), eff_title)
        if name:
            return name, "web"
    if llm_web is not None:
        try:
            name = str(llm_web(eff_title, author) or "").strip()
        except Exception:
            name = ""
        if name:
            return name, "web_ai"
    # Каталоги ищут только по названию: у короткого однословного («Песок») находится чужая книга.
    if catalog is None:
        catalog = best_web_author
    if len(_norm(eff_title).split(" ")) >= 2 or len(_norm(eff_title)) >= 12:
        try:
            c_fn, c_ln = catalog(eff_title)
        except Exception:
            c_fn, c_ln = "", ""
        if c_ln:
            return f"{c_fn} {c_ln}".strip(), "web"
    return "", ""


AUTHOR_RECHECK_MS = 3 * 24 * 3600 * 1000  # как долго не перепроверять автора, если в прошлый раз он не нашёлся


def check_signature(title, author) -> str:
    return "\x1f".join((str(title or "").strip(), str(author or "").strip()))


def is_open_suspect(fix: dict | None, title: str, author: str, stem: str = "", *, now_ms: int | None = None,
                    checked_at=0, checked_sig="", ignored_sig="") -> bool:
    """Нужна ли книге проверка с учётом прошлых исправлений.

    «Отменено» пользователем не трогаем. «Исправлено» перепроверяем, пока автор не указан,
    записан с инициалами или в косвенном падеже, но не чаще раза в ``AUTHOR_RECHECK_MS``: прошлое
    исправление могло лишь почистить название, а автор мог не найтись (нет сети, поиск отказал).
    Записи старого вида без отметки ``author_checked_at`` перепроверяются сразу.
    Проверка, которая ничего не нашла, не повторяется в течение ``AUTHOR_RECHECK_MS``, пока название и автор не изменились.
    """
    state = str((fix or {}).get("state") or "")
    if state == STATE_REVERTED:
        return False
    if ignored_sig and ignored_sig == check_signature(title, author):
        return False  # пользователь оставил как есть; вернётся, если название или автор изменятся
    if state == STATE_APPLIED:
        if not (blank_author(author) or is_abbreviated_author(author) or has_oblique_author(author)):
            return False
        now = int(now_ms if now_ms is not None else time.time() * 1000)
        try:
            checked = int((fix or {}).get("author_checked_at") or 0)
        except (TypeError, ValueError):
            checked = 0
        return now - checked >= AUTHOR_RECHECK_MS
    if checked_at and checked_sig == check_signature(title, author):
        now = int(now_ms if now_ms is not None else time.time() * 1000)
        try:
            if now - int(checked_at) < AUTHOR_RECHECK_MS:
                return False
        except (TypeError, ValueError):
            pass
    return is_suspect(title, author, stem)


# -- Диалог метаданных при сохранении (этап F): ввод пользователя ---------------------------------

USER_FIELD_MAX = 300
USER_SERIES_NO_MAX = 9999
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f​-‏ -‮⁦-⁩﻿]")


def clean_user_text(value, limit: int = USER_FIELD_MAX) -> tuple[str, bool]:
    """Очищает строку пользователя: управляющие и невидимые символы, лишние пробелы.

    Возвращает ``(текст, слишком_длинно)``; текст не обрезается молча.
    """
    if value is None:
        return "", False
    s = _CTRL_RE.sub(" ", str(value))
    s = _SPACES_RE.sub(" ", s).strip()
    return s, len(s) > limit


def split_author(display: str) -> tuple[str, str, str]:
    """«Имя Фамилия» → (имя, отчество, фамилия): первое слово — имя, последнее — фамилия."""
    parts = [p for p in str(display or "").split(" ") if p]
    if not parts:
        return "", "", ""
    if len(parts) == 1:
        return "", "", parts[0]
    return parts[0], " ".join(parts[1:-1]), parts[-1]


def sanitize_user_values(raw, *, current_author: str = "", lang: str = "ru") -> tuple[dict | None, dict]:
    """Проверяет четыре поля диалога. Возвращает ``(values, errors)``; при ошибках ``values`` = None.

    values: ``title``, ``author`` (строка «Имя Фамилия», пустая — автора не менять),
    ``series`` (пустая — серии нет), ``series_no`` (int 1..9999 или None).
    Автор из одного слова допустим, только если он совпадает с текущим (тогда он не меняется).
    """
    from .i18n import tr

    src = raw if isinstance(raw, dict) else {}
    errors: dict[str, str] = {}
    out: dict = {}
    for key in ("title", "author", "series"):
        text, too_long = clean_user_text(src.get(key))
        if too_long:
            errors[key] = tr("meta.err.too_long", lang, max_len=USER_FIELD_MAX)
        out[key] = text
    if not out["title"] and "title" not in errors:
        errors["title"] = tr("meta.err.title_empty", lang)
    cur_author = clean_user_text(current_author)[0]
    if (out["author"] and "author" not in errors and out["author"] != cur_author
            and len(out["author"].split(" ")) < 2):
        errors["author"] = tr("meta.err.author_full", lang)
    no_raw = src.get("series_no")
    series_no = None
    if no_raw not in (None, ""):
        if isinstance(no_raw, bool):
            errors["series_no"] = tr("meta.err.series_no_range", lang)
        else:
            try:
                f = float(str(no_raw).strip())
                if f != int(f):
                    raise ValueError
                series_no = int(f)
            except (TypeError, ValueError, OverflowError):
                errors["series_no"] = tr("meta.err.series_no_range", lang)
            else:
                if not 1 <= series_no <= USER_SERIES_NO_MAX:
                    errors["series_no"] = tr("meta.err.series_no_range", lang)
        if series_no is not None and not out["series"] and "series_no" not in errors:
            errors["series_no"] = tr("meta.err.series_no_needs_series", lang)
    out["series_no"] = series_no if "series_no" not in errors else None
    if errors:
        return None, errors
    return out, {}


def needs_review(current: dict, prop: Proposal | None, stem: str = "", *, ai_meta_edits: bool = False,
                 mode: str = "unverified", verified: bool = False) -> tuple[bool, str]:
    """Нужен ли диалог при сохранении: есть предложение, данные подозрительны или их без проверки дал ИИ.

    ``mode`` — настройка ``metadata_review_on_save``: ``off`` — никогда; ``unverified`` (и прежнее
    ``ask``) — только пока паспорт не подтверждён (``verified``) и есть что проверить; ``always`` —
    при каждом сохранении (причина ``always``, если проверять нечего).
    """
    mode = str(mode or "unverified").strip().lower()
    if mode == "off":
        return False, "off"
    if mode != "always" and verified:
        return False, "verified"
    if prop is not None:
        return True, "proposal"
    if is_suspect(str(current.get("title") or ""), str(current.get("author") or ""), stem):
        return True, "suspect"
    if ai_meta_edits:
        return True, "pipeline_ai"
    if mode == "always":
        return True, "always"
    return False, "none"


def is_auto_applicable(prop: Proposal) -> bool:
    return bool(prop.garbage_original and prop.method == "ai" and prop.confidence >= AUTO_APPLY_CONFIDENCE)


def make_fix_record(
    *,
    original: dict,
    applied: dict,
    method: str,
    confidence: float,
    applied_at_ms: int,
    file_written: bool = False,
    sha256_before: str = "",
    sha256_after: str = "",
    state: str = STATE_APPLIED,
) -> dict:
    """Значение поля ``metadata_fix`` записи библиотеки (аддитивное, версия 1)."""
    return {
        "v": METADATA_FIX_VERSION,
        "state": state,
        "original": dict(original),
        "applied": dict(applied),
        "method": method,
        "confidence": round(float(confidence), 2),
        "applied_at": int(applied_at_ms),
        "author_checked_at": int(applied_at_ms),  # автор искался вместе с предложением; повтор — позже
        "file_written": bool(file_written),
        "sha256_before": sha256_before,
        "sha256_after": sha256_after,
    }
