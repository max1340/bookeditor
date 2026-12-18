"""Слияние одного автора, записанного по-разному («Николай Грошев» / «Грошев Н.Г.»).

Чистый Python без сети и UI. При подтверждении слияния обновляются паспорта затронутых книг
(через единую точку записи), а ``author_aliases.json`` хранит правило автоподстановки для будущих
импортов и батч-историю для реального отката (``unmerge``).

Три уровня:

1. **Безопасное слияние** — тот же набор полных слов в другом порядке или регистре:
   «Николай Грошев», «Грошев Николай», «грошев, николай», «Грошев Николай» (с ё/е).
   Выполняется автоматически.
2. **Подсказки** — «Николай Грошев» и «Грошев Н.Г.» или близкие варианты имени при той же фамилии
   («Джоан Роулинг» / «Джоанн Роулинг»). Только предлагаются, решает пользователь.
3. **Таблица псевдонимов и батч-история** — подтверждённые пользователем слияния (``AuthorAliasStore``)
   и персистентный кэш ИИ-проверки (``AuthorAiCache``).
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import threading
import time
import uuid
from collections import Counter, defaultdict
from pathlib import Path
from typing import Iterable, Mapping

NO_AUTHOR = "Без автора"
ALIASES_FILE = "author_aliases.json"
ALIASES_VERSION = 2
AI_CACHE_FILE = "author_ai_cache.json"
AI_CACHE_VERSION = 1
AI_CACHE_TTL_SEC = 7 * 86400

# Сокращение — до трёх букв с точкой, не хвост длинного слова: «Н.», «Дж.», «Ю.»
_INITIAL_DOT_RE = re.compile(r"(?<![^\W\d_])([^\W\d_]{1,3})\.")
_WORD_RE = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)*", re.UNICODE)
_MULTI_AUTHOR_RE = re.compile(r"[;/&]|\s(?:и|and)\s", re.IGNORECASE)
_MAX_TOKENS = 4


def _fold(token: str) -> str:
    return token.casefold().replace("ё", "е")


def parse_name(display: str) -> list[str] | None:
    """Слова имени без регистра и «ё»: «Н.Г.» → ``['н', 'г']``.

    ``None`` — имя не годится для сопоставления (пусто, «Без автора», несколько авторов,
    слишком длинное).
    """
    text = str(display or "").strip()
    if not text or text == NO_AUTHOR or _MULTI_AUTHOR_RE.search(text):
        return None
    text = _INITIAL_DOT_RE.sub(lambda m: m.group(1)[0] + " ", text)
    words = [_fold(w) for w in _WORD_RE.findall(text)]
    if not words or len(words) > _MAX_TOKENS:
        return None
    return words


def alias_key(display: str) -> str:
    """Ключ записи в таблице псевдонимов: все порядки слов одного имени дают один ключ."""
    words = parse_name(display)
    if not words:
        return _fold(str(display or "").strip())
    if all(len(w) > 1 for w in words) and len(words) >= 2:
        return "|".join(sorted(words))
    return " ".join(words)


def _nominative_words(words: list[str]) -> list[str]:
    """Приводит слова полного имени к именительному падежу (для сопоставления падежей одного автора)."""
    if not words:
        return words
    from .metadata_fix import normalize_author_nominative, normalize_name_words

    if len(words) >= 2 and all(len(w) > 1 for w in words):
        normed = normalize_name_words(words)
        return [_fold(w) for w in normed]
    full = [w for w in words if len(w) > 1]
    if len(full) == 1 and len(words) >= 2:
        # Одно полное слово + инициалы («Грошеву Н.Г.»): правим только явный косвенный падеж фамилии
        _, nl = normalize_author_nominative("", full[0])
        nl_fold = _fold(nl)
        if nl_fold != full[0]:
            return [nl_fold if w == full[0] else w for w in words]
    return words


def _is_oblique_display(display: str) -> bool:
    words = parse_name(display)
    if not words:
        return False
    return _nominative_words(words) != words


def safe_key(display: str) -> str | None:
    """Ключ безопасного слияния: только имена из 2+ полных слов, без инициалов."""
    words = parse_name(display)
    if not words or len(words) < 2 or any(len(w) < 2 for w in words):
        return None
    return "|".join(sorted(_nominative_words(words)))


def _candidates(display: str) -> list[tuple[str, str, str | None]]:
    """Варианты (фамилия, первая буква имени, полное имя или ``None``) для подсказок."""
    words = parse_name(display)
    if not words:
        return []
    words = _nominative_words(words)
    full = [w for w in words if len(w) > 1]
    initials = [w for w in words if len(w) == 1]
    if not full:
        return []
    if initials and len(full) == 1:
        # «Грошев Н.Г.» или «Н. Грошев»: единственное полное слово — фамилия
        return [(full[0], initials[0], None)]
    if not initials and len(full) in (2, 3):
        out = [(full[0], full[1][0], full[1])]
        if full[-1] != full[0]:
            out.append((full[-1], full[0][0], full[0]))
        return out
    return []


def resolve_alias(display: str, aliases: Mapping[str, str]) -> str:
    """Конечное имя после цепочки псевдонимов (защита от циклов)."""
    seen: set[str] = set()
    current = display
    for _ in range(12):
        key = alias_key(current)
        if key in seen:
            break
        seen.add(key)
        nxt = aliases.get(key)
        if not nxt or alias_key(nxt) == key:
            break
        current = nxt
    return current


def build_author_map(
    counts: Mapping[str, int],
    aliases: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Для каждого показываемого имени — имя группы на полке.

    ``counts`` — сколько книг у каждого показываемого имени. «Без автора» не трогаем.
    """
    aliases = aliases or {}
    targets = {alias_key(v) for v in aliases.values()}
    effective: dict[str, str] = {}
    eff_counts: Counter[str] = Counter()
    for name, n in counts.items():
        eff = name if name == NO_AUTHOR else resolve_alias(name, aliases)
        effective[name] = eff
        eff_counts[eff] += int(n or 0)

    buckets: dict[str, list[str]] = defaultdict(list)
    for name in eff_counts:
        key = safe_key(name) if name != NO_AUTHOR else None
        buckets[key if key is not None else f"\0{name}"].append(name)

    canonical: dict[str, str] = {}
    for members in buckets.values():
        if len(members) == 1:
            canonical[members[0]] = members[0]
            continue
        members.sort(key=lambda m: (alias_key(m) not in targets, _is_oblique_display(m), -eff_counts[m], -len(m), m))
        for m in members:
            canonical[m] = members[0]
    return {name: canonical[effective[name]] for name in counts}


def _levenshtein(a: str, b: str) -> int:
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
    for i, ca in enumerate(a, 1):
        curr = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def _first_names_fuzzy_match(fa: str, fb: str) -> bool:
    """Нечёткое совпадение полных имён при общей фамилии («Джоан» / «Джоанн»)."""
    if fa == fb:
        return True
    if not fa or not fb or fa[0] != fb[0]:
        return False
    if min(len(fa), len(fb)) < 4:
        return False
    if _levenshtein(fa, fb) <= 1:
        return True
    return difflib.SequenceMatcher(None, fa, fb).ratio() >= 0.80


def is_fuzzy_pair(a: str, b: str) -> bool:
    """True, если пара авторов совпадает лишь нечётко по разным полным именам («Алина» / «Арина»)."""
    if not a or not b:
        return False
    if alias_key(a) == alias_key(b):
        return False
    sa, sb = safe_key(a), safe_key(b)
    if sa and sb and sa == sb:
        return False
    wa, wb = parse_name(a) or [], parse_name(b) or []
    # Если хотя бы у одной стороны есть инициалы — это не нечёткое сравнение полных имён.
    if any(len(w) == 1 for w in wa) or any(len(w) == 1 for w in wb):
        return False
    ca, cb = _candidates(a), _candidates(b)
    saw_fuzzy = False
    for sur_a, init_a, full_a in ca:
        for sur_b, init_b, full_b in cb:
            if sur_a != sur_b or init_a != init_b:
                continue
            if full_a and full_b:
                if full_a == full_b:
                    return False
                if _first_names_fuzzy_match(full_a, full_b):
                    saw_fuzzy = True
    return saw_fuzzy


def suggest_duplicates(
    groups: Mapping[str, int],
    dismissed: Iterable[Iterable[str]] = (),
) -> list[dict]:
    """Пары групп, похожие на одного автора (фамилия + первая буква имени / близкое имя).

    ``groups`` — имя группы (после :func:`build_author_map`) → число книг. Если у обеих
    сторон полное имя и оно явно разное («Николай Грошев» / «Наталья Грошев»), пару не
    предлагаем. Пары, отклонённые пользователем, пропускаются.
    """
    skip = {frozenset(alias_key(x) for x in pair) for pair in dismissed}
    buckets: dict[tuple[str, str], list[tuple[str, str | None]]] = defaultdict(list)
    for name in groups:
        if name == NO_AUTHOR:
            continue
        seen: set[tuple[str, str]] = set()
        for surname, initial, full in _candidates(name):
            if (surname, initial) in seen:
                continue
            seen.add((surname, initial))
            buckets[(surname, initial)].append((name, full))

    found: dict[frozenset[str], dict] = {}
    for members in buckets.values():
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                (a, fa), (b, fb) = members[i], members[j]
                if a == b or (fa and fb and not _first_names_fuzzy_match(fa, fb)):
                    continue
                is_fuzzy = bool(fa and fb and fa != fb)
                pair = frozenset((alias_key(a), alias_key(b)))
                if pair in skip:
                    continue
                if pair in found:
                    if not is_fuzzy and found[pair].get("fuzzy"):
                        found[pair]["fuzzy"] = False
                    continue
                # Целевое имя — то, что без инициалов; иначе — где больше книг.
                a_has_initials = any(len(w) == 1 for w in (parse_name(a) or []))
                b_has_initials = any(len(w) == 1 for w in (parse_name(b) or []))
                if a_has_initials != b_has_initials:
                    into, source = (b, a) if a_has_initials else (a, b)
                elif groups[a] >= groups[b]:
                    into, source = a, b
                else:
                    into, source = b, a
                found[pair] = {
                    "into": into,
                    "source": source,
                    "into_count": int(groups[into]),
                    "source_count": int(groups[source]),
                    "fuzzy": is_fuzzy,
                }
    return sorted(
        found.values(),
        key=lambda s: (-(s["into_count"] + s["source_count"]), s["into"], s["source"]),
    )


# --- Проверка через ИИ -------------------------------------------------------------------
# Модель получает пронумерованный список имён и возвращает группы номеров. Выдуманные номера и
# «объединения» людей с разными полными именами отсекаются здесь, до показа пользователю.

MIN_AI_CONFIDENCE = 0.6
AI_CHUNK_SIZE = 120
AI_CHUNK_OVERLAP = 20
_AI_REASON_MAX = 160


def _case_similar(fa: str, fb: str) -> bool:
    """Близкие основы с одной первой буквой (падежные формы или опечатка: «жюль»/«жюля», «джоан»/«джоанн»)."""
    if fa == fb:
        return True
    if not fa or not fb or fa[0] != fb[0]:
        return False
    if _first_names_fuzzy_match(fa, fb):
        return True
    if min(len(fa), len(fb)) >= 4 and difflib.SequenceMatcher(None, fa, fb).ratio() >= 0.75:
        return True
    return False


def names_conflict(a: str, b: str) -> bool:
    """Заведомо разные люди: общая фамилия, но разные полные имена («Николай» / «Наталья» Грошев)."""
    ca, cb = _candidates(a), _candidates(b)
    clash = False
    for sa, ia, fa in ca:
        for sb, ib, fb in cb:
            if not _case_similar(sa, sb):
                continue
            if fa and fb and not _case_similar(fa, fb):
                clash = True
            elif ia == ib:
                return False  # где-то имена совместимы
    return clash


def _translit_key(name: str) -> str:
    """Ключ сортировки для разбивки на пачки: рядом оказываются записи одной фамилии, в т.ч. латиницей."""
    from .metadata_fix import translit  # поздний импорт: metadata_fix сам зависит от library

    words = parse_name(name) or [_fold(str(name or ""))]
    full = sorted(w for w in words if len(w) > 1) or words
    return translit(full[0])


def ai_chunks(names: Iterable[str], size: int = AI_CHUNK_SIZE, overlap: int = AI_CHUNK_OVERLAP) -> list[list[str]]:
    """Делит имена на пачки для запросов к модели; соседние пачки перекрываются, чтобы не терять пары."""
    ordered = sorted({str(n) for n in names if str(n).strip() and str(n) != NO_AUTHOR}, key=lambda n: (_translit_key(n), n))
    if len(ordered) <= size:
        return [ordered] if len(ordered) >= 2 else []
    step = max(1, size - overlap)
    chunks = []
    for start in range(0, len(ordered), step):
        part = ordered[start:start + size]
        if len(part) >= 2:
            chunks.append(part)
        if start + size >= len(ordered):
            break
    return chunks


def parse_ai_groups(raw, id_to_name: Mapping[int, str]) -> list[dict]:
    """Проверяет ответ модели ``{"groups":[{"ids":[..],"confidence":0.9,"reason":".."}]}``.

    Оставляет только известные номера, группы из 2+ разных имён и уверенность не ниже порога.
    Возвращает ``[{"names": [...], "confidence": float, "reason": str}]``.
    """
    if not isinstance(raw, dict):
        return []
    groups = raw.get("groups")
    if not isinstance(groups, list):
        return []
    out: list[dict] = []
    for g in groups:
        if not isinstance(g, dict) or not isinstance(g.get("ids"), list):
            continue
        names: list[str] = []
        for i in g["ids"]:
            try:
                name = id_to_name.get(int(i))
            except (TypeError, ValueError):
                continue
            if name and name not in names:
                names.append(name)
        if len(names) < 2:
            continue
        try:
            conf = max(0.0, min(1.0, float(g.get("confidence"))))
        except (TypeError, ValueError):
            conf = 0.0
        if conf < MIN_AI_CONFIDENCE:
            continue
        reason = " ".join(str(g.get("reason") or "").split())[:_AI_REASON_MAX]
        out.append({"names": names, "confidence": round(conf, 2), "reason": reason})
    return out


def _current_group(name: str, by_key: Mapping[str, str], aliases: Mapping[str, str]) -> str | None:
    """Имя группы на полке сейчас для имени, найденного моделью раньше (после слияний оно могло смениться)."""
    resolved = resolve_alias(name, aliases)
    for cand in (resolved, name):
        hit = by_key.get(alias_key(cand))
        if hit:
            return hit
        skey = safe_key(cand)
        if skey and by_key.get("s:" + skey):
            return by_key["s:" + skey]
    return None


def ai_suggestions(
    ai_groups: Iterable[Mapping],
    groups: Mapping[str, int],
    aliases: Mapping[str, str] | None = None,
    dismissed: Iterable[Iterable[str]] = (),
) -> list[dict]:
    """Пары «слить» по группам модели, актуальные на сейчас.

    ``groups`` — текущие группы на полке (имя → число книг). Уже объединённые, отклонённые и
    исчезнувшие имена пропускаются; пары с разными полными именами не показываются.
    """
    aliases = aliases or {}
    by_key: dict[str, str] = {}
    for g in groups:
        by_key[alias_key(g)] = g
        sk = safe_key(g)
        if sk:
            by_key["s:" + sk] = g
    skip = {frozenset(alias_key(x) for x in pair) for pair in dismissed}
    found: dict[frozenset[str], dict] = {}
    for grp in ai_groups:
        current: list[str] = []
        for name in grp.get("names") or []:
            cur = _current_group(name, by_key, aliases)
            if cur and cur != NO_AUTHOR and cur not in current:
                current.append(cur)
        if len(current) < 2:
            continue

        def rank(n: str):
            has_init = any(len(w) == 1 for w in (parse_name(n) or []))
            has_cyr = any("а" <= ch.lower() <= "я" or ch.lower() == "ё" for ch in n)
            # без инициалов → больше книг → кириллица (библиотека русская) → по алфавиту
            return (has_init, -int(groups.get(n, 0)), not has_cyr, n)

        current.sort(key=rank)
        into = current[0]
        for source in current[1:]:
            pair = frozenset((alias_key(into), alias_key(source)))
            if pair in skip or pair in found or names_conflict(into, source):
                continue
            found[pair] = {
                "into": into,
                "source": source,
                "into_count": int(groups.get(into, 0)),
                "source_count": int(groups.get(source, 0)),
                "confidence": float(grp.get("confidence") or 0),
                "reason": str(grp.get("reason") or ""),
            }
    return sorted(found.values(), key=lambda s: (-s["confidence"], s["into"], s["source"]))


def author_names_hash(names: Iterable[str]) -> str:
    """Стабильный SHA-256 хэш набора имён авторов для персистентного кэша ИИ-проверки."""
    cleaned = sorted({
        " ".join(str(n or "").split()).casefold()
        for n in names
        if str(n or "").strip() and str(n or "").strip() != NO_AUTHOR
    })
    return hashlib.sha256("\n".join(cleaned).encode("utf-8")).hexdigest()


class AuthorAiCache:
    """Персистентный кэш результатов ИИ-проверки авторов по хэшу набора имён."""

    def __init__(self, data_dir: Path | str):
        self.path = Path(data_dir) / AI_CACHE_FILE
        self._lock = threading.RLock()

    def get(
        self,
        names_hash: str,
        *,
        model: str = "",
        max_age_sec: float | None = AI_CACHE_TTL_SEC,
    ) -> dict | None:
        if not names_hash:
            return None
        wanted_model = str(model or "").strip()
        with self._lock:
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception:
                return None
            if not isinstance(raw, dict):
                return None
            if raw.get("version") != AI_CACHE_VERSION or raw.get("names_hash") != names_hash:
                return None
            cached_model = str(raw.get("model") or "").strip()
            if wanted_model and cached_model and cached_model != wanted_model:
                return None
            checked_at = int(raw.get("checked_at") or 0)
            if max_age_sec is not None:
                now_ms = int(time.time() * 1000)
                if checked_at <= 0 or (now_ms - checked_at) > int(float(max_age_sec) * 1000):
                    return None
            groups = raw.get("groups")
            if not isinstance(groups, list):
                return None
            clean_groups = [
                {
                    "names": [str(x) for x in g.get("names", []) if str(x).strip()],
                    "confidence": float(g.get("confidence") or 0.0),
                    "reason": str(g.get("reason") or ""),
                }
                for g in groups
                if isinstance(g, dict) and isinstance(g.get("names"), list) and len(g.get("names")) >= 2
            ]
            return {
                "names_hash": names_hash,
                "model": cached_model,
                "checked_at": checked_at,
                "groups": clean_groups,
            }

    def save(self, names_hash: str, groups: list[dict], *, model: str = "") -> None:
        if not names_hash:
            return
        with self._lock:
            from . import durable

            payload = {
                "version": AI_CACHE_VERSION,
                "names_hash": names_hash,
                "model": str(model or ""),
                "checked_at": int(time.time() * 1000),
                "groups": list(groups or []),
            }
            durable.write_bytes(self.path, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))

    def clear(self) -> None:
        with self._lock:
            try:
                if self.path.is_file():
                    self.path.unlink()
            except OSError:
                pass


class AuthorAliasStore:
    """Подтверждённые слияния, отклонённые подсказки и история батчей: ``author_aliases.json``.

    Отдельный файл: формат ``library.json`` не меняется. Ключ — :func:`alias_key`.
    """

    MAX_HISTORY = 200

    def __init__(self, data_dir: Path | str):
        self.path = Path(data_dir) / ALIASES_FILE
        self._lock = threading.RLock()

    def _read(self) -> dict:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        aliases = raw.get("aliases") if isinstance(raw.get("aliases"), dict) else {}
        dismissed = raw.get("dismissed") if isinstance(raw.get("dismissed"), list) else []
        history = raw.get("history") if isinstance(raw.get("history"), list) else []
        clean_aliases = {
            str(k): {"from": str(v.get("from") or k), "to": str(v.get("to") or "")}
            for k, v in aliases.items()
            if isinstance(v, dict) and v.get("to")
        }
        clean_dismissed = [
            [str(x) for x in pair[:2]]
            for pair in dismissed
            if isinstance(pair, list) and len(pair) >= 2
        ]
        clean_history = [
            {
                "id": str(b.get("id") or ""),
                "sources": [str(s) for s in (b.get("sources") or []) if str(s).strip()],
                "into": str(b.get("into") or ""),
                "created_at": int(b.get("created_at") or 0),
                "books": [
                    {
                        "entry_id": str(bk.get("entry_id") or ""),
                        "prev_author": str(bk.get("prev_author") or ""),
                        "new_author": str(bk.get("new_author") or ""),
                        "prev_verified": bool(bk.get("prev_verified")),
                    }
                    for bk in (b.get("books") or [])
                    if isinstance(bk, dict) and bk.get("entry_id")
                ],
            }
            for b in history
            if isinstance(b, dict) and b.get("id") and b.get("into")
        ]
        return {"aliases": clean_aliases, "dismissed": clean_dismissed, "history": clean_history}

    def _write(self, data: dict) -> None:
        from . import durable

        payload = {"version": ALIASES_VERSION, **data}
        durable.write_bytes(self.path, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))

    def aliases(self) -> dict[str, str]:
        """``{ключ источника: целевое имя}`` для :func:`build_author_map`."""
        with self._lock:
            return {k: v["to"] for k, v in self._read()["aliases"].items()}

    def entries(self) -> list[dict]:
        """Слияния для списка «Объединённые»: ``[{from, to}]``."""
        with self._lock:
            return [{"from": v["from"], "to": v["to"]} for v in self._read()["aliases"].values()]

    def dismissed(self) -> list[list[str]]:
        with self._lock:
            return self._read()["dismissed"]

    def merge(self, sources: Iterable[str], target: str) -> int:
        """Сводит ``sources`` в ``target``; возвращает число новых записей."""
        target = str(target or "").strip()
        src_list = [str(s or "").strip() for s in sources]
        if not target or target == NO_AUTHOR:
            return 0
        with self._lock:
            data = self._read()
            aliases = data["aliases"]
            flat = {k: v["to"] for k, v in aliases.items()}
            final = resolve_alias(target, flat)
            tkey = alias_key(final)
            changed = 0
            for src in src_list:
                skey = alias_key(src)
                if not src or src == NO_AUTHOR or skey == tkey:
                    continue
                # всё, что вело в источник, ведёт в цель
                for rec in aliases.values():
                    if alias_key(rec["to"]) == skey:
                        rec["to"] = final
                aliases[skey] = {"from": src, "to": final}
                changed += 1
            if changed:
                # объединённое больше не может быть «отклонённой» подсказкой
                merged = {alias_key(s) for s in src_list} | {tkey}
                data["dismissed"] = [
                    p for p in data["dismissed"]
                    if not (alias_key(p[0]) in merged and alias_key(p[1]) in merged)
                ]
                self._write(data)
            return changed

    def unmerge(self, name: str, *, keep_sources: Iterable[str] | None = None) -> int:
        """Разъединяет: убирает слияния, где ``name`` источник или цель.

        ``keep_sources`` — ключи источников, которые нельзя удалять (книги не откатились
        из-за ошибки или обработки и остаются в истории для повтора).
        """
        key = alias_key(name)
        keep_keys: set[str] = set()
        for x in (keep_sources or ()):
            s = str(x or "").strip()
            if s:
                keep_keys.add(s)
                keep_keys.add(alias_key(s))
        with self._lock:
            data = self._read()
            keep = {
                k: v for k, v in data["aliases"].items()
                if (k != key and alias_key(v["to"]) != key) or k in keep_keys
            }
            removed = len(data["aliases"]) - len(keep)
            if removed:
                data["aliases"] = keep
                self._write(data)
            return removed

    def repoint_aliases(self, sources: Iterable[str], target: str) -> int:
        """Перенаправляет существующие правила ``sources`` на новую цель ``target`` (например при откате B→C в цепочке A→B→C)."""
        target = str(target or "").strip()
        if not target or target == NO_AUTHOR:
            return 0
        tkey = alias_key(target)
        src_keys = {alias_key(s) for s in sources if str(s or "").strip()}
        if not src_keys:
            return 0
        with self._lock:
            data = self._read()
            changed = 0
            for k, rec in data["aliases"].items():
                if k in src_keys and k != tkey and rec.get("to") != target:
                    rec["to"] = target
                    changed += 1
            if changed:
                self._write(data)
            return changed

    def dismiss(self, a: str, b: str) -> None:
        """Запоминает «это разные люди»."""
        pair = sorted([alias_key(a), alias_key(b)])
        with self._lock:
            data = self._read()
            known = {tuple(sorted(alias_key(x) for x in p)) for p in data["dismissed"]}
            if tuple(pair) in known:
                return
            data["dismissed"].append([a, b])
            self._write(data)

    def record_batch(self, sources: Iterable[str], target: str, books: list[dict],
                     *, batch_id: str = "") -> dict:
        """Сохраняет батч реального слияния книг для отката в ``unmerge``.

        ``batch_id`` — устойчивый идентификатор (журнал восстановления): батч с тем же id не
        дублируется, а дополняется недостающими книгами (повтор после обрыва).
        """
        target = str(target or "").strip()
        src_list = [str(s or "").strip() for s in sources if str(s or "").strip()]
        clean_books = [
            {
                "entry_id": str(b.get("entry_id") or ""),
                "prev_author": str(b.get("prev_author") or ""),
                "new_author": str(b.get("new_author") or target),
                "prev_verified": bool(b.get("prev_verified")),
            }
            for b in books
            if isinstance(b, dict) and b.get("entry_id")
        ]
        batch = {
            "id": str(batch_id or "").strip() or uuid.uuid4().hex[:12],
            "sources": src_list,
            "into": target,
            "created_at": int(time.time() * 1000),
            "books": clean_books,
        }
        with self._lock:
            data = self._read()
            if batch_id:
                same = next((b for b in data["history"] if b.get("id") == batch["id"]), None)
                if same is not None:
                    known = {bk["entry_id"] for bk in same["books"]}
                    same["books"].extend(bk for bk in clean_books if bk["entry_id"] not in known)
                    self._write(data)
                    return same
            data["history"].append(batch)
            if len(data["history"]) > self.MAX_HISTORY:
                data["history"] = data["history"][-self.MAX_HISTORY:]
            self._write(data)
        return batch

    def batches(self) -> list[dict]:
        with self._lock:
            return list(self._read()["history"])

    def find_batches_for(self, name: str) -> list[dict]:
        """Батчи слияния, где ``name`` — цель или источник (от новых к старым)."""
        key = alias_key(str(name or ""))
        if not key:
            return []
        with self._lock:
            out = []
            for b in reversed(self._read()["history"]):
                if alias_key(b.get("into", "")) == key or any(alias_key(s) == key for s in (b.get("sources") or [])):
                    out.append(b)
            return out

    def remove_batches(
        self,
        batch_ids: Iterable[str],
        *,
        remaining_books: Mapping[str, list[dict]] | None = None,
        prune_entries: Mapping[str, Iterable[str]] | None = None,
    ) -> int:
        """Удаляет завершённые батчи, оставляет невосстановленные книги и чистит откаченные книги из последующих батчей."""
        ids = {str(x) for x in batch_ids if str(x)}
        prune = {
            str(bid): {str(eid) for eid in eids if str(eid)}
            for bid, eids in (prune_entries or {}).items()
            if str(bid) and eids
        }
        if not ids and not prune:
            return 0
        rem = remaining_books or {}
        with self._lock:
            data = self._read()
            new_hist: list[dict] = []
            changed = 0
            for b in data["history"]:
                bid = str(b.get("id") or "")
                if bid in ids:
                    changed += 1
                    left = rem.get(bid)
                    if left:
                        nb = dict(b)
                        nb["books"] = list(left)
                        new_hist.append(nb)
                    continue
                drop_eids = prune.get(bid)
                if drop_eids:
                    books_before = list(b.get("books") or [])
                    kept = [bk for bk in books_before if str(bk.get("entry_id") or "") not in drop_eids]
                    if len(kept) != len(books_before):
                        changed += 1
                    if kept:
                        nb = dict(b)
                        nb["books"] = kept
                        new_hist.append(nb)
                    continue
                new_hist.append(b)
            if changed:
                data["history"] = new_hist
                self._write(data)
            return changed
