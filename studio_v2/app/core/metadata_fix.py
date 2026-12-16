# -*- coding: utf-8 -*-
"""Исправление названий, авторов и серий (этап 3): чистый Python, без ИИ-клиента и без ввода-вывода.

Здесь только правила: очистка «мусорных» названий из имени файла, проверка ответа ИИ на
выдумывание (название и автор должны подтверждаться текстом книги или именем файла),
выбор предложения и его статуса. Запрос к модели — в ``pipeline.engine``, запись в файл —
в ``formats.fb2_meta``, хранение — в ``library``.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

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


def normalize_author_nominative(first_name: str, last_name: str) -> tuple[str, str]:
    """Приводит русское имя/фамилию из косвенного падежа («Николая Грошев», «Анны Грошевой»)
    в именительный, не ломая корректные имена («Илья», «Никита», «Александра Маринина»,
    «Анна Грошева», «Ник Перумов», «Макс Фрай», «Александр Дюма»).
    """
    fn = str(first_name or "").strip()
    ln = str(last_name or "").strip()
    morph = _get_morph()
    if morph is None:
        return fn, ln
    fn_ok = _is_cyr_word(fn)
    ln_ok = _is_cyr_word(ln)
    if not fn_ok and not ln_ok:
        return fn, ln

    f_parses = morph.parse(fn) if fn_ok else []
    l_parses = morph.parse(ln) if ln_ok else []
    f_nomn = _first_nomn_genders(f_parses) if fn_ok else set()
    l_nomn = _last_nomn_genders(ln, l_parses) if ln_ok else set()

    if fn_ok and ln_ok:
        if _genders_compatible(f_nomn, l_nomn):
            return fn, ln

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
                return fn, ln
            g = obl_f.tag.gender if obl_f.tag.gender in ("masc", "femn") else None
            new_fn_raw = _inflect_nomn(obl_f, g)
            new_fn = _match_case(fn, new_fn_raw) if new_fn_raw else fn
            new_ln = ln
            if (g and g not in l_nomn and "any" not in l_nomn) or not l_nomn:
                obl_l = _best_oblique_last(l_parses, g)
                new_ln_raw = _inflect_nomn(obl_l, g)
                if new_ln_raw:
                    new_ln = _match_case(ln, new_ln_raw)
            return new_fn, new_ln

        # Имя допускает именительный падеж, но по роду не согласуется с фамилией:
        # 1) «Александра Пушкин» -> имя в косвенном падеже муж. рода, фамилия уже в nomn masc.
        for g in ("masc", "femn"):
            if g in l_nomn and g not in f_nomn:
                obl_f = _best_oblique_first(f_parses, g)
                if obl_f is not None and "Name" in obl_f.tag:
                    new_fn_raw = _inflect_nomn(obl_f, g)
                    if new_fn_raw:
                        return _match_case(fn, new_fn_raw), ln

        # 2) «Николай Грошева» / «Анна Грошевой» -> имя в nomn, правим фамилию под род имени.
        for g in ("masc", "femn"):
            if g in f_nomn:
                obl_l = _best_oblique_last(l_parses, g)
                if obl_l is not None:
                    new_ln_raw = _inflect_nomn(obl_l, g)
                    if new_ln_raw:
                        return fn, _match_case(ln, new_ln_raw)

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
                return (
                    _match_case(fn, new_fn_raw) if new_fn_raw else fn,
                    _match_case(ln, new_ln_raw) if new_ln_raw else ln,
                )
        return fn, ln

    if fn_ok and not f_nomn:
        obl_f = _best_oblique_first(f_parses)
        if obl_f is not None and "Name" in obl_f.tag:
            g = obl_f.tag.gender if obl_f.tag.gender in ("masc", "femn") else None
            new_fn_raw = _inflect_nomn(obl_f, g)
            if new_fn_raw:
                return _match_case(fn, new_fn_raw), ln
    if ln_ok and not l_nomn:
        obl_l = _best_oblique_last(l_parses)
        if obl_l is not None and "Surn" in obl_l.tag:
            g = obl_l.tag.gender if obl_l.tag.gender in ("masc", "femn") else None
            new_ln_raw = _inflect_nomn(obl_l, g)
            if new_ln_raw:
                return fn, _match_case(ln, new_ln_raw)
    return fn, ln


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


def author_source(first_name: str, last_name: str, sample: str, filename_text: str) -> str:
    """Подтверждена ли фамилия автора текстом книги или именем файла."""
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


def validate_ai_result(data, *, sample: str, filename_text: str) -> dict | None:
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
        out["author_source"] = author_source(out["first_name"], out["last_name"], sample, filename_text)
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
) -> Proposal | None:
    """Собирает предложение из очистки, библиотеки и (необязательно) проверенного ответа ИИ.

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


def sanitize_user_values(raw, *, current_author: str = "") -> tuple[dict | None, dict]:
    """Проверяет четыре поля диалога. Возвращает ``(values, errors)``; при ошибках ``values`` = None.

    values: ``title``, ``author`` (строка «Имя Фамилия», пустая — автора не менять),
    ``series`` (пустая — серии нет), ``series_no`` (int 1..9999 или None).
    Автор из одного слова допустим, только если он совпадает с текущим (тогда он не меняется).
    """
    src = raw if isinstance(raw, dict) else {}
    errors: dict[str, str] = {}
    out: dict = {}
    for key in ("title", "author", "series"):
        text, too_long = clean_user_text(src.get(key))
        if too_long:
            errors[key] = f"Не длиннее {USER_FIELD_MAX} символов"
        out[key] = text
    if not out["title"] and "title" not in errors:
        errors["title"] = "Название не может быть пустым"
    cur_author = clean_user_text(current_author)[0]
    if (out["author"] and "author" not in errors and out["author"] != cur_author
            and len(out["author"].split(" ")) < 2):
        errors["author"] = "Укажите имя и фамилию через пробел"
    no_raw = src.get("series_no")
    series_no = None
    if no_raw not in (None, ""):
        if isinstance(no_raw, bool):
            errors["series_no"] = "Номер — целое число от 1 до 9999"
        else:
            try:
                f = float(str(no_raw).strip())
                if f != int(f):
                    raise ValueError
                series_no = int(f)
            except (TypeError, ValueError, OverflowError):
                errors["series_no"] = "Номер — целое число от 1 до 9999"
            else:
                if not 1 <= series_no <= USER_SERIES_NO_MAX:
                    errors["series_no"] = "Номер — целое число от 1 до 9999"
        if series_no is not None and not out["series"] and "series_no" not in errors:
            errors["series_no"] = "Номер указывается только вместе с серией"
    out["series_no"] = series_no if "series_no" not in errors else None
    if errors:
        return None, errors
    return out, {}


def needs_review(current: dict, prop: Proposal | None, stem: str = "", *, ai_meta_edits: bool = False) -> tuple[bool, str]:
    """Нужен ли диалог при сохранении: есть предложение, данные подозрительны или их без проверки дал ИИ."""
    if prop is not None:
        return True, "proposal"
    if is_suspect(str(current.get("title") or ""), str(current.get("author") or ""), stem):
        return True, "suspect"
    if ai_meta_edits:
        return True, "pipeline_ai"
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
        "file_written": bool(file_written),
        "sha256_before": sha256_before,
        "sha256_after": sha256_after,
    }
