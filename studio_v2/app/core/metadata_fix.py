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
_LEADING_NUM_RE = re.compile(r"^(\d{1,3})_+(?=\D)")
_SPACES_RE = re.compile(r"\s+")
_NON_WORD_RE = re.compile(r"[^0-9a-zа-я]+")
_CYR_RE = re.compile(r"[А-Яа-яЁё]")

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


def clean_title(raw: str) -> CleanResult:
    """Убирает расширение, подчёркивания, релизные хвосты; ведущий «10_» считает номером в серии."""
    src = str(raw or "").strip()
    s = _EXT_RE.sub("", src)
    series_no: int | None = None
    m = _LEADING_NUM_RE.match(s)
    if m:
        series_no = int(m.group(1))
        s = s[m.end():]
    s = s.replace("_", " ")
    s = _RELEASE_TAIL_RE.sub("", s)
    s = _SPACES_RE.sub(" ", s).strip(" .-–—")
    return CleanResult(title=s, series_no=series_no, changed=(s != src))


def is_garbage_title(raw: str, stem: str = "") -> bool:
    """«Мусорное» название: пустое, с подчёркиваниями, ведущим номером-через-«_» или релизным хвостом."""
    s = str(raw or "").strip()
    if not s:
        return True
    if "_" in s:
        return True
    if _RELEASE_TAIL_RE.search(s.replace("_", " ")):
        return True
    return False


def blank_author(author) -> bool:
    """Автор не указан или это заглушка (Unknown, «Неизвестный автор», «Без автора»)."""
    return library.normalize_author_display(author) == _NO_AUTHOR


def is_suspect(title: str, author: str, stem: str = "") -> bool:
    """Нужна ли книге проверка метаданных (для кнопки «Исправить названия»)."""
    return is_garbage_title(title, stem) or blank_author(author)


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


def build_proposal(
    *,
    current_title: str,
    current_author: str,
    stem: str,
    ai: dict | None = None,
) -> Proposal | None:
    """Собирает предложение из очистки и (необязательно) проверенного ответа ИИ.

    ``None`` — менять нечего. Автор предлагается только тогда, когда текущего нет.
    """
    garbage = is_garbage_title(current_title, stem)
    base_title = current_title if str(current_title or "").strip() else stem
    cleaned = clean_title(base_title)
    prop = Proposal(garbage_original=garbage, series_no=cleaned.series_no)
    prop.title = cleaned.title
    prop.confidence = CLEAN_ONLY_CONFIDENCE
    if cleaned.changed:
        prop.sources["title"] = "filename"
    if ai:
        prop.method = "ai"
        prop.confidence = float(ai.get("confidence") or 0.0)
        if ai.get("title"):
            prop.title = str(ai["title"])
            prop.sources["title"] = str(ai.get("title_source") or "ai")
        if blank_author(current_author):
            prop.first_name = str(ai.get("first_name") or "")
            prop.last_name = str(ai.get("last_name") or "")
            if prop.first_name or prop.last_name:
                prop.sources["author"] = str(ai.get("author_source") or "ai")
        if ai.get("series"):
            prop.series = str(ai["series"])
            prop.sources["series"] = "ai"
            if ai.get("series_no"):
                prop.series_no = int(ai["series_no"])
        if ai.get("dropped"):
            prop.notes.append("Не подтверждено текстом и отброшено: " + ", ".join(ai["dropped"]))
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
