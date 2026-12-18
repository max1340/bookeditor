# -*- coding: utf-8 -*-
"""Пакетный аудит паспортов книг («Приёмка»): локальная очистка, детектор дублей, ИИ-проверка пачки.

Чистый Python: без webview/clr/tkinter/HTTP. Запросы к модели делает движок
(``FB2RepairEngineV2.audit_books_metadata_batch``): здесь — только данные, промпт и проверка ответа.
Этап 4 («Паспорта книг» в «Порядке в библиотеке», бейджи форматов) строит на этом API.

Публичный API (стабильный контракт)
-----------------------------------
Данные (все с ``to_dict()``/``from_dict()`` для JSON):
    ``AuditBookInput``      — одна книга: ``book_id``, ``title``, ``author``, ``series``, ``series_no``,
                              ``fmt``, ``filename``, ``sample``, ``text_head``, ``cover_sha``, ``source``
                              (``"queue"`` | ``"library"``).
    ``AuditSuggestion``     — предложение по паспорту: ``book_id``, ``kind``, ``current``/``proposed``
                              (словари ``title/author/series/series_no``), ``reason``, ``confidence``,
                              ``origin`` (``local|ai|duplicate``), ``conflict_id``.
    ``BookDuplicateConflict`` — группа «одна и та же книга»: ``conflict_id``, ``book_ids``, ``formats``,
                              ``reasons`` (``title|text|cover``), ``fields`` (по полям — значения книг,
                              только там, где они различаются), ``has_conflict``.

Функции:
    ``read_book_head(path)``           → ``{"fmt", "sample", "text_head", "cover_sha"}`` (быстро, без полного разбора).
    ``local_suggestion(book)``         → ``AuditSuggestion | None`` (только очистка названия, без ИИ).
    ``find_duplicate_conflicts(batch, library=())`` → ``list[BookDuplicateConflict]``.
    ``conflict_suggestions(conflicts, books)``      → ``list[AuditSuggestion]`` (``kind="format_conflict"``).
    ``chunk_books(books, size=BATCH_SIZE)``         → пачки до ``BATCH_SIZE`` книг.
    ``build_prompt(batch, canonical_authors)``      → ``(system, user)``.
    ``parse_ai_response(data, batch, canonical_authors)`` → ``list[AuditSuggestion]`` (проверено текстом/именем файла).
    ``merge_suggestions(local, ai)``                → одно предложение на книгу.
    ``audit_local(books, library=())``              → локальная часть целиком (очистка + дубли).

``kind``: ``clean_title | wrong_author | missing_author | author_variant | series_detected | format_conflict``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
import zipfile
from dataclasses import asdict, dataclass, field
from itertools import combinations
from pathlib import Path
from typing import Iterable, Sequence

from . import author_merge
from . import metadata_fix as mfix
from .formats._staging import book_file_lock, win_long_path
from .formats.registry import OUTPUT_FORMATS

BATCH_SIZE = 20
SAMPLE_CHARS = 700          # сколько текста книги уходит в запрос (на книгу)
HEAD_CHARS = 1000           # окно для шинглов
SHINGLE_WORDS = 3
TEXT_SIMILARITY = 0.6       # Жаккар по шинглам начала текста
MAX_CANONICAL_AUTHORS = 150
MAX_READ_BYTES = 40 * 1024 * 1024

KIND_CLEAN_TITLE = "clean_title"
KIND_WRONG_AUTHOR = "wrong_author"
KIND_MISSING_AUTHOR = "missing_author"
KIND_AUTHOR_VARIANT = "author_variant"
KIND_SERIES = "series_detected"
KIND_FORMAT_CONFLICT = "format_conflict"
KINDS = (KIND_CLEAN_TITLE, KIND_WRONG_AUTHOR, KIND_MISSING_AUTHOR, KIND_AUTHOR_VARIANT, KIND_SERIES,
         KIND_FORMAT_CONFLICT)
_AI_KINDS = (KIND_CLEAN_TITLE, KIND_WRONG_AUTHOR, KIND_MISSING_AUTHOR, KIND_AUTHOR_VARIANT, KIND_SERIES)

ORIGIN_LOCAL = "local"
ORIGIN_AI = "ai"
ORIGIN_DUPLICATE = "duplicate"

PASSPORT_FIELDS = ("title", "author", "series", "series_no")


def series_number(value: str) -> int | float | None:
    from .formats.epub_native.opf import _fmt_index

    number = _fmt_index(value)
    if not number:
        return None
    return float(number) if "." in number else int(number)


# -- Данные -------------------------------------------------------------------------------------


@dataclass
class AuditBookInput:
    book_id: str
    title: str = ""
    author: str = ""
    series: str = ""
    series_no: int | float | None = None
    fmt: str = ""
    filename: str = ""
    sample: str = ""
    text_head: str = ""
    cover_sha: str = ""
    source: str = "queue"

    def passport(self) -> dict:
        return {"title": self.title, "author": self.author, "series": self.series, "series_no": self.series_no}

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict) -> "AuditBookInput":
        names = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in dict(raw or {}).items() if k in names})


@dataclass
class AuditSuggestion:
    book_id: str
    kind: str
    current: dict = field(default_factory=dict)
    proposed: dict = field(default_factory=dict)
    reason: str = ""
    confidence: float = 0.0
    origin: str = ORIGIN_LOCAL
    conflict_id: str = ""

    def changed_fields(self) -> list[str]:
        out = []
        for key in PASSPORT_FIELDS:
            if _field_differs(key, self.current.get(key), self.proposed.get(key)):
                out.append(key)
        return out

    def to_dict(self) -> dict:
        d = asdict(self)
        d["changes"] = self.changed_fields()
        return d

    @classmethod
    def from_dict(cls, raw: dict) -> "AuditSuggestion":
        names = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in dict(raw or {}).items() if k in names})


@dataclass
class BookDuplicateConflict:
    conflict_id: str
    book_ids: list[str] = field(default_factory=list)
    formats: dict = field(default_factory=dict)      # book_id -> формат
    reasons: list[str] = field(default_factory=list)  # title | text | cover
    fields: dict = field(default_factory=dict)       # поле -> {book_id: значение}, только различающиеся
    has_conflict: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict) -> "BookDuplicateConflict":
        names = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in dict(raw or {}).items() if k in names})


# -- Нормализация -------------------------------------------------------------------------------


def title_key(title: str) -> str:
    """Ключ сравнения названий: регистр, «ё», пунктуация, хвосты форматов и номеров файлов не важны."""
    s = mfix.clean_title(str(title or "")).title or str(title or "")
    return mfix._norm(s)


def _norm_str(v) -> str:
    return mfix._norm(str(v if v is not None else ""))


def _field_differs(key: str, a, b) -> bool:
    if key == "series_no":
        try:
            a_i = int(a) if a not in (None, "") else None
            b_i = int(b) if b not in (None, "") else None
        except (TypeError, ValueError):
            return str(a) != str(b)
        return a_i != b_i
    if key == "author":
        return _author_differs(a, b)
    return " ".join(str(a or "").split()) != " ".join(str(b or "").split())


def _author_differs(a, b) -> bool:
    sa, sb = str(a or "").strip(), str(b or "").strip()
    if mfix.blank_author(sa) and mfix.blank_author(sb):
        return False
    if mfix.blank_author(sa) != mfix.blank_author(sb):
        return True
    ka, kb = author_merge.alias_key(sa), author_merge.alias_key(sb)
    if ka and ka == kb:
        # одинаковый набор слов; различием считаем только явный косвенный падеж
        return author_merge.safe_key(sa) != author_merge.safe_key(sb)
    return True


def _shingles(text: str) -> set[str]:
    words = mfix._norm(text).split(" ")
    words = [w for w in words if w]
    if len(words) < SHINGLE_WORDS:
        return {" ".join(words)} if words else set()
    return {" ".join(words[i:i + SHINGLE_WORDS]) for i in range(len(words) - SHINGLE_WORDS + 1)}


def text_similarity(a: str, b: str) -> float:
    """Жаккар по шинглам (триграммы слов) начала текста; 0.0, если текста мало."""
    sa, sb = _shingles(a[:HEAD_CHARS]), _shingles(b[:HEAD_CHARS])
    if len(sa) < 8 or len(sb) < 8:
        return 0.0
    inter = len(sa & sb)
    union = len(sa | sb)
    return inter / union if union else 0.0


def _authors_compatible(a: str, b: str) -> bool:
    """Авторы не противоречат друг другу (один пуст, совпадают или записаны иначе)."""
    if mfix.blank_author(a) or mfix.blank_author(b):
        return True
    if not _author_differs(a, b):
        return True
    # одна фамилия (с учётом падежа) и имена не противоречат — иначе это разные люди
    same_surname = any(author_merge._case_similar(sa, sb)
                       for sa, _ia, _fa in author_merge._candidates(a)
                       for sb, _ib, _fb in author_merge._candidates(b))
    return same_surname and not author_merge.names_conflict(a, b)


# -- Локальная очистка --------------------------------------------------------------------------


def local_suggestion(book: AuditBookInput) -> AuditSuggestion | None:
    """Очистка названия без ИИ: расширение, релизные хвосты, диапазоны глав, номер в начале (→ номер серии)."""
    title = str(book.title or "").strip()
    stem = Path(book.filename).stem if book.filename else ""
    base = title or stem
    if not base:
        return None
    cleaned = mfix.clean_title(base)
    if not cleaned.changed or not cleaned.title:
        return None
    proposed = {"title": cleaned.title, "author": book.author, "series": book.series, "series_no": book.series_no}
    if cleaned.series_no and not book.series:
        proposed["series_no"] = None  # номер без серии не храним
    return AuditSuggestion(
        book_id=book.book_id, kind=KIND_CLEAN_TITLE, current=book.passport(), proposed=proposed,
        reason="Название очищено от технических хвостов имени файла", confidence=mfix.CLEAN_ONLY_CONFIDENCE,
        origin=ORIGIN_LOCAL,
    )


# -- Детектор дублей и конфликтов форматов -------------------------------------------------------


class _DSU:
    def __init__(self, n: int):
        self.p = list(range(n))

    def find(self, x: int) -> int:
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


def duplicate_reasons(a: AuditBookInput, b: AuditBookInput) -> list[str]:
    reasons: list[str] = []
    ka, kb = title_key(a.title), title_key(b.title)
    same_cover = bool(a.cover_sha and a.cover_sha.strip()) and a.cover_sha == b.cover_sha
    if ka == kb and len(ka) >= 3:
        # В разных форматах перед основным текстом могут идти аннотация и копирайт.
        formats = {str(bk.fmt).strip().lower() for bk in (a, b)}
        if _authors_compatible(a.author, b.author) or (
            same_cover and len(formats) == 2 and formats.issubset(OUTPUT_FORMATS)
        ):
            reasons.append("title")
    if same_cover:
        reasons.append("cover")
    if a.text_head and b.text_head and text_similarity(a.text_head, b.text_head) >= TEXT_SIMILARITY:
        reasons.append("text")
    # Обложка одна на серию: одной обложки без совпадения названия или текста мало.
    if reasons == ["cover"]:
        return []
    # Начало текста совпадает у книг с общей «шапкой» издательства: при явно разных названиях
    # (обе записаны нормально и одно не содержит другое) только по тексту дублем не считаем.
    if reasons == ["text"] and ka and kb and ka != kb and ka not in kb and kb not in ka \
            and not mfix.is_garbage_title(a.title) and not mfix.is_garbage_title(b.title):
        return []
    return reasons


def _build_conflicts(books: Sequence[AuditBookInput], dsu: _DSU,
                     pair_reasons: dict[tuple[int, int], list[str]],
                     *, require_below: int | None = None) -> list[BookDuplicateConflict]:
    groups: dict[int, list[int]] = {}
    for idx in range(len(books)):
        groups.setdefault(dsu.find(idx), []).append(idx)
    out: list[BookDuplicateConflict] = []
    for members in groups.values():
        if len(members) < 2:
            continue
        if require_below is not None and not any(m < require_below for m in members):
            continue
        members.sort()
        ids = [books[m].book_id for m in members]
        reasons: list[str] = []
        for (i, j), rs in pair_reasons.items():
            if i in members and j in members:
                reasons.extend(r for r in rs if r not in reasons)
        fields: dict = {}
        for key in PASSPORT_FIELDS:
            vals = {books[m].book_id: getattr(books[m], key) for m in members}
            first = next(iter(vals.values()))
            if any(_field_differs(key, first, v) for v in vals.values()):
                fields[key] = vals
        cid = hashlib.sha1("|".join(sorted(ids)).encode("utf-8")).hexdigest()[:12]
        out.append(BookDuplicateConflict(
            conflict_id=cid, book_ids=ids, formats={books[m].book_id: books[m].fmt for m in members},
            reasons=reasons, fields=fields, has_conflict=bool(fields),
        ))
    out.sort(key=lambda c: c.conflict_id)
    return out


def find_duplicate_conflicts(batch: Sequence[AuditBookInput],
                             library: Sequence[AuditBookInput] = ()) -> list[BookDuplicateConflict]:
    """Группы «одна и та же книга» среди пачки и библиотеки (минимум одна книга пачки в группе).

    Связь: совпадение нормализованного названия при непротиворечивых авторах, совпадение начала
    текста (шинглы ~1000 символов) или названия и обложки в разных форматах. Книги библиотеки между собой
    сравниваются отдельной функцией :func:`find_library_format_conflicts`.
    """
    books = list(batch) + [b for b in library if b.book_id not in {x.book_id for x in batch}]
    n_batch = len(batch)
    dsu = _DSU(len(books))
    pair_reasons: dict[tuple[int, int], list[str]] = {}
    for i in range(n_batch):
        for j in range(len(books)):
            if j <= i and j < n_batch:
                continue
            if j == i:
                continue
            rs = duplicate_reasons(books[i], books[j])
            if rs:
                dsu.union(i, j)
                pair_reasons[(i, j)] = rs
    return _build_conflicts(books, dsu, pair_reasons, require_below=n_batch)


def find_library_format_conflicts(library: Sequence[AuditBookInput]) -> list[BookDuplicateConflict]:
    """Группы «одна и та же книга» внутри библиотеки (без O(n²): бакеты по названию и обложке)."""
    books = list(library)
    if len(books) < 2:
        return []
    buckets: dict[str, list[int]] = {}
    for idx, b in enumerate(books):
        tk = title_key(b.title)
        if len(tk) >= 3:
            buckets.setdefault(f"t:{tk}", []).append(idx)
        if b.cover_sha:
            buckets.setdefault(f"c:{b.cover_sha}", []).append(idx)
    dsu = _DSU(len(books))
    pair_reasons: dict[tuple[int, int], list[str]] = {}
    checked: set[tuple[int, int]] = set()
    for idxs in buckets.values():
        if len(idxs) < 2:
            continue
        for pos_a in range(len(idxs)):
            for pos_b in range(pos_a + 1, len(idxs)):
                i, j = idxs[pos_a], idxs[pos_b]
                if i > j:
                    i, j = j, i
                if (i, j) in checked:
                    continue
                checked.add((i, j))
                rs = duplicate_reasons(books[i], books[j])
                if rs:
                    dsu.union(i, j)
                    pair_reasons[(i, j)] = rs
    return _build_conflicts(books, dsu, pair_reasons)


def conflict_suggestions(conflicts: Iterable[BookDuplicateConflict],
                         books: Sequence[AuditBookInput],
                         *,
                         sources: tuple[str, ...] | set[str] = ("queue",)) -> list[AuditSuggestion]:
    """``format_conflict`` для каждой книги из ``sources`` в группе с расхождением метаданных.

    Если при совпадении названия и обложки авторы противоречат друг другу, показываем текущие
    паспорта для ручной проверки. Иначе предлагаем самый полный паспорт группы.
    """
    by_id = {b.book_id: b for b in books}
    allowed = set(sources)
    out: list[AuditSuggestion] = []
    for c in conflicts:
        if not c.has_conflict:
            continue
        members = [by_id[i] for i in c.book_ids if i in by_id]
        # Очередь показывает только строки предложений. Не назначаем автора по полноте
        # паспорта или порядку импорта, даже если в группе есть книга без автора.
        authors = set(c.fields.get("author", {}).values())
        if "title" in c.reasons and "cover" in c.reasons and any(
            not _authors_compatible(a, b) for a, b in combinations(authors, 2)
        ):
            reason = "В разных форматах указаны разные авторы. Проверьте автора вручную."
            if len(members) == 1 and len(authors) == 2:
                first, second = sorted(authors)
                reason = f"В разных форматах указаны «{first}» и «{second}». Проверьте автора вручную."
            for m in members:
                if m.source in allowed:
                    out.append(AuditSuggestion(
                        book_id=m.book_id, kind=KIND_FORMAT_CONFLICT, current=m.passport(), proposed=m.passport(),
                        reason=reason,
                        origin=ORIGIN_DUPLICATE, conflict_id=c.conflict_id,
                    ))
            continue
        if len(members) < 2:
            continue

        def score(b: AuditBookInput) -> int:
            s = 0
            s += 2 if b.title.strip() and not mfix.is_garbage_title(b.title) else 0
            s += 2 if not mfix.blank_author(b.author) and not mfix.is_abbreviated_author(b.author) else 0
            s += 1 if b.series.strip() else 0
            return s

        best = max(members, key=score)
        for m in members:
            if m.book_id == best.book_id or m.source not in allowed:
                continue
            proposed = best.passport()
            sug = AuditSuggestion(
                book_id=m.book_id, kind=KIND_FORMAT_CONFLICT, current=m.passport(), proposed=proposed,
                reason="Та же книга в другом формате записана иначе", confidence=0.5,
                origin=ORIGIN_DUPLICATE, conflict_id=c.conflict_id,
            )
            if sug.changed_fields():
                out.append(sug)
    return out


# -- Батчинг и промпт ---------------------------------------------------------------------------


def chunk_books(books: Sequence[AuditBookInput], size: int = BATCH_SIZE) -> list[list[AuditBookInput]]:
    size = max(1, int(size))
    return [list(books[i:i + size]) for i in range(0, len(books), size)]


def canonical_author_list(names: Iterable[str], limit: int = MAX_CANONICAL_AUTHORS) -> list[str]:
    """Канонические авторы библиотеки для подсказки модели: без пустых и повторов, не более ``limit``."""
    seen: set[str] = set()
    out: list[str] = []
    for raw in names:
        s = " ".join(str(raw or "").split())
        if not s or s == author_merge.NO_AUTHOR or mfix.blank_author(s) or mfix.is_abbreviated_author(s):
            continue
        k = s.casefold()
        if k in seen:
            continue
        seen.add(k)
        out.append(s)
        if len(out) >= limit:
            break
    return out


def build_prompt(batch: Sequence[AuditBookInput], canonical_authors: Iterable[str] = ()) -> tuple[str, str]:
    system = (
        "Ты проверяешь паспорта (название, автор, серия) пачки электронных книг перед добавлением в библиотеку. "
        "Для каждой книги тебе дают номер, имя файла, текущие название и автора и начало текста. "
        "Найди ошибки: мусор в названии (имя файла, номера, релизные хвосты, диапазоны глав) — kind=clean_title; "
        "в поле автора стоит издательство, переводчик, сайт или другой не автор — kind=wrong_author; "
        "автор не указан — kind=missing_author; автор записан иначе, чем у того же человека в списке "
        "«Авторы библиотеки» (падеж, порядок слов, инициалы, транслитерация) — kind=author_variant, "
        "и тогда пиши имя ТОЧНО как в списке; название содержит серию и номер тома — kind=series_detected. "
        "Используй ТОЛЬКО факты из имени файла и текста или имена из списка авторов библиотеки: ничего "
        "не выдумывай и не угадывай по памяти. Нет уверенности — не включай книгу в ответ. "
        "Имя (first_name) и фамилию (last_name) пиши в именительном падеже. "
        "Ответь СТРОГО JSON-объектом вида "
        '{"books": [{"id": 1, "kind": "clean_title", "title": "...", "first_name": "...", "last_name": "...", '
        '"series": "...", "series_no": 0, "reason": "коротко, почему", "confidence": 0.0}]}, '
        "где confidence от 0 до 1; пустая строка означает «поле не менять». Без другого текста."
    )
    authors = canonical_author_list(canonical_authors)
    lines: list[str] = []
    if authors:
        lines.append("Авторы библиотеки: " + "; ".join(authors))
        lines.append("")
    lines.append("Книги:")
    for i, b in enumerate(batch, 1):
        sample = " ".join(str(b.sample or "").split())[:SAMPLE_CHARS] or "(текст недоступен)"
        lines.append(
            f"{i}. Файл: {b.filename or '(нет)'} | Название: {b.title or '(пусто)'} | "
            f"Автор: {b.author or '(пусто)'} | Серия: {b.series or '(нет)'}\n   Начало: {sample}"
        )
    return system, "\n".join(lines)


def _clean_reason(value) -> str:
    s = " ".join(str(value or "").split()) if isinstance(value, str) else ""
    return s[:200]


def _author_state_kind(current_author: str) -> str:
    return KIND_MISSING_AUTHOR if mfix.blank_author(current_author) else KIND_WRONG_AUTHOR


def parse_ai_response(data, batch: Sequence[AuditBookInput],
                      canonical_authors: Iterable[str] = ()) -> list[AuditSuggestion]:
    """Проверяет ответ модели: номера — только из пачки, поля — только подтверждённые текстом/файлом/списком.

    Неизвестные ``kind`` и книги, у которых после проверки нечего менять, отбрасываются.
    Один сбой одной записи не ломает остальные.
    """
    rows = data.get("books") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("Invalid metadata audit response: expected a books array")
    canon = canonical_author_list(canonical_authors)
    out: list[AuditSuggestion] = []
    seen: set[int] = set()
    for row in rows:
        try:
            if not isinstance(row, dict):
                continue
            try:
                idx = int(row.get("id"))
            except (TypeError, ValueError):
                continue
            if idx < 1 or idx > len(batch) or idx in seen:
                continue
            seen.add(idx)
            book = batch[idx - 1]
            kind = str(row.get("kind") or "").strip()
            if kind not in _AI_KINDS:
                continue
            stem = Path(book.filename).stem if book.filename else ""
            checked = mfix.validate_ai_result(
                row, sample=book.sample, filename_text=f"{stem} {book.title}", extra_authors=canon,
            )
            if checked is None:
                continue
            proposed = dict(book.passport())
            if checked["title"]:
                t = mfix.clean_title(checked["title"]).title or checked["title"]
                proposed["title"] = t
            new_author = f"{checked['first_name']} {checked['last_name']}".strip()
            if new_author:
                if kind == KIND_AUTHOR_VARIANT and canon:
                    match = next((c for c in canon if author_merge.alias_key(c) == author_merge.alias_key(new_author)), "")
                    if not match:
                        new_author = ""
                    else:
                        new_author = match
                if new_author:
                    proposed["author"] = new_author
            if checked["series"]:
                proposed["series"] = checked["series"]
                proposed["series_no"] = checked["series_no"] or (
                    book.series_no if checked["series"] == book.series else None
                )
            sug = AuditSuggestion(
                book_id=book.book_id, kind=kind, current=book.passport(), proposed=proposed,
                reason=_clean_reason(row.get("reason")), confidence=checked["confidence"], origin=ORIGIN_AI,
            )
            changed = sug.changed_fields()
            if not changed:
                continue
            # kind должен соответствовать тому, что реально меняется
            if "author" in changed and kind in (KIND_CLEAN_TITLE, KIND_SERIES):
                sug.kind = _author_state_kind(book.author)
            elif "author" not in changed and kind in (KIND_WRONG_AUTHOR, KIND_MISSING_AUTHOR, KIND_AUTHOR_VARIANT):
                sug.kind = KIND_SERIES if "series" in changed else KIND_CLEAN_TITLE
            out.append(sug)
        except Exception:  # одна плохая запись не должна ронять пачку
            continue
    return out


def merge_suggestions(local: AuditSuggestion | None, ai: AuditSuggestion | None) -> AuditSuggestion | None:
    """Одно предложение на книгу: ответ ИИ важнее локальной очистки, недостающие поля берутся из очистки."""
    if ai is None:
        return local
    if local is None:
        return ai
    merged = dict(ai.proposed)
    if not _field_differs("title", ai.current.get("title"), ai.proposed.get("title")):
        merged["title"] = local.proposed.get("title") or merged.get("title")
    sug = AuditSuggestion(
        book_id=ai.book_id, kind=ai.kind, current=dict(ai.current), proposed=merged, reason=ai.reason,
        confidence=ai.confidence, origin=ORIGIN_AI, conflict_id=ai.conflict_id,
    )
    return sug if sug.changed_fields() else local


def audit_local(books: Sequence[AuditBookInput],
                library: Sequence[AuditBookInput] = ()) -> tuple[list[AuditSuggestion], list[BookDuplicateConflict]]:
    """Локальная часть аудита (без ИИ): очистка названий + конфликты форматов/дубли."""
    out: list[AuditSuggestion] = []
    for b in books:
        s = local_suggestion(b)
        if s is not None:
            out.append(s)
    conflicts = find_duplicate_conflicts(books, library)
    return out, conflicts


# -- Чтение начала книги -------------------------------------------------------------------------

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_ENC_RE = re.compile(rb"""encoding\s*=\s*["']([A-Za-z0-9_\-]+)["']""")
_ENTITIES = {"&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&apos;": "'", "&nbsp;": " "}


def _plain(markup: str) -> str:
    s = re.sub(r"<(script|style)\b.*?</\1>", " ", markup, flags=re.S | re.I)
    s = _TAG_RE.sub(" ", s)
    for k, v in _ENTITIES.items():
        s = s.replace(k, v)
    return _WS_RE.sub(" ", s).strip()


def _decode_xml(raw: bytes) -> str:
    m = _ENC_RE.search(raw[:300])
    enc = m.group(1).decode("ascii", "ignore") if m else "utf-8"
    try:
        return raw.decode(enc, "replace")
    except LookupError:
        return raw.decode("utf-8", "replace")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest() if data else ""


def _fb2_head(raw: bytes) -> dict:
    text = _decode_xml(raw)
    cover_sha = ""
    m = re.search(r"<coverpage>.*?href\s*=\s*[\"']#?([^\"']+)[\"']", text, re.S | re.I)
    if m:
        bid = re.escape(m.group(1))
        b = re.search(rf"<binary[^>]+id\s*=\s*[\"']{bid}[\"'][^>]*>(.*?)</binary>", text, re.S | re.I)
        if b:
            try:
                cover_sha = _sha(base64.b64decode(re.sub(r"\s+", "", b.group(1)), validate=False))
            except (binascii.Error, ValueError):
                cover_sha = ""
    ann = re.search(r"<annotation>(.*?)</annotation>", text, re.S | re.I)
    ann_txt = _plain(ann.group(1))[:400] if ann else ""
    body = re.search(r"<body\b[^>]*>(.*?)(?:</body>|$)", text, re.S | re.I)
    body_txt = _plain(re.sub(r"<title>.*?</title>", " ", body.group(1)[:200_000], flags=re.S | re.I)) if body else ""
    sample = (f"Аннотация: {ann_txt}\n\n" if ann_txt else "") + body_txt[:1500]
    return {"sample": sample, "text_head": body_txt[:HEAD_CHARS], "cover_sha": cover_sha}


def _epub_head(zf: zipfile.ZipFile) -> dict:
    names = zf.namelist()
    opf_name = ""
    try:
        cont = zf.read("META-INF/container.xml").decode("utf-8", "replace")
        m = re.search(r"full-path\s*=\s*[\"']([^\"']+)[\"']", cont)
        opf_name = m.group(1) if m else ""
    except KeyError:
        pass
    if not opf_name or opf_name not in names:
        opf_name = next((n for n in names if n.lower().endswith(".opf")), "")
    if not opf_name:
        return {"sample": "", "text_head": "", "cover_sha": ""}
    base = opf_name.rsplit("/", 1)[0] + "/" if "/" in opf_name else ""
    opf = zf.read(opf_name).decode("utf-8", "replace")
    manifest: dict[str, tuple[str, str]] = {}
    for m in re.finditer(r"<item\b([^>]*)>", opf, re.I):
        attrs = m.group(1)
        iid = re.search(r"\bid\s*=\s*[\"']([^\"']+)", attrs)
        href = re.search(r"\bhref\s*=\s*[\"']([^\"']+)", attrs)
        props = re.search(r"\bproperties\s*=\s*[\"']([^\"']+)", attrs)
        if iid and href:
            manifest[iid.group(1)] = (href.group(1), props.group(1) if props else "")
    cover_href = ""
    cm = re.search(r"<meta\b[^>]*name\s*=\s*[\"']cover[\"'][^>]*content\s*=\s*[\"']([^\"']+)", opf, re.I) or \
        re.search(r"<meta\b[^>]*content\s*=\s*[\"']([^\"']+)[\"'][^>]*name\s*=\s*[\"']cover[\"']", opf, re.I)
    if cm and cm.group(1) in manifest:
        cover_href = manifest[cm.group(1)][0]
    if not cover_href:
        cover_href = next((h for h, p in manifest.values() if "cover-image" in p), "")
    cover_sha = ""
    if cover_href:
        from urllib.parse import unquote
        member = unquote(base + cover_href)
        if member in names and zf.getinfo(member).file_size <= 8 * 1024 * 1024:
            cover_sha = _sha(zf.read(member))
    spine = re.findall(r"<itemref\b[^>]*idref\s*=\s*[\"']([^\"']+)", opf, re.I)
    chunks: list[str] = []
    total = 0
    for idref in spine[:12]:
        href = manifest.get(idref, ("", ""))[0]
        if not href:
            continue
        from urllib.parse import unquote
        member = unquote(base + href.split("#", 1)[0])
        if member not in names or zf.getinfo(member).file_size > 2 * 1024 * 1024:
            continue
        txt = _plain(zf.read(member).decode("utf-8", "replace"))
        if len(txt) < 40:
            continue
        chunks.append(txt)
        total += len(txt)
        if total >= 2500:
            break
    body_txt = " ".join(chunks)
    return {"sample": body_txt[:1500], "text_head": body_txt[:HEAD_CHARS], "cover_sha": cover_sha}


def head_from_xml(xml_text: str, path="") -> dict:
    """То же, что ``read_book_head``, но из FB2-текста в памяти (обработанная книга): файл не открывается."""
    name = str(path).lower()
    fmt = "epub" if name.endswith(".epub") else ("fb2" if name.endswith((".fb2", ".zip")) else Path(name).suffix.lstrip("."))
    out = {"fmt": fmt, "sample": "", "text_head": "", "cover_sha": ""}
    try:
        out.update(_fb2_head(str(xml_text or "").encode("utf-8")))
    except Exception:
        pass
    return out


def read_book_head(path) -> dict:
    """Быстрое чтение начала книги: ``{"fmt", "sample", "text_head", "cover_sha"}``.

    Не строит XML-дерево и не загружает главы; при любой ошибке — пустые поля (аудит идёт дальше).
    """
    p = Path(str(path))
    name = p.name.lower()
    out = {"fmt": "", "sample": "", "text_head": "", "cover_sha": ""}
    try:
        if name.endswith(".epub"):
            out["fmt"] = "epub"
            with book_file_lock(p), zipfile.ZipFile(win_long_path(p), "r") as zf:
                out.update(_epub_head(zf))
        elif name.endswith(".fb2.zip") or name.endswith(".zip"):
            out["fmt"] = "fb2"
            with zipfile.ZipFile(p, "r") as zf:
                member = next((n for n in zf.namelist() if n.lower().endswith(".fb2")), "")
                if member and zf.getinfo(member).file_size <= MAX_READ_BYTES:
                    out.update(_fb2_head(zf.read(member)))
        elif name.endswith(".fb2"):
            out["fmt"] = "fb2"
            if p.stat().st_size <= MAX_READ_BYTES:
                out.update(_fb2_head(p.read_bytes()))
        else:
            out["fmt"] = p.suffix.lower().lstrip(".")
    except Exception:
        pass
    return out
