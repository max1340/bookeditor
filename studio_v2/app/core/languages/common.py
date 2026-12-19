"""Shared parsing, distance, dictionary and review helpers."""
from __future__ import annotations
import ast
import json
import re
from typing import Any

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


_SVC_START_RE = re.compile(r"\*{3}\s*start of (?:th(?:e|is) )?project gutenberg", re.IGNORECASE)
_SVC_END_RE = re.compile(r"\*{3}\s*end of (?:th(?:e|is) )?project gutenberg", re.IGNORECASE)
_SVC_PARA_RE = re.compile(
    r"project gutenberg|gutenberg\.org|gutenberg literary archive|"
    r"litres\.ru|ООО\s*[«\"]ЛитРес|конец ознакомительного фрагмента|"
    r"текст предоставлен ООО",
    re.IGNORECASE,
)


def service_paragraph_indices(texts: list[str]) -> set[int]:
    """Индексы абзацев служебного текста (лицензия Project Gutenberg, ЛитРес и т. п.).

    Служебный текст не должен проходить ни типографику, ни ИИ-вычитку: это юридические
    формулировки, а не авторский текст. Если в книге есть маркеры «*** START/END OF …»,
    служебными считаются все абзацы до START и после END; абзацы с явными
    упоминаниями проекта/площадки — служебные всегда.
    """
    n = len(texts)
    start_idx = next((i for i, t in enumerate(texts) if _SVC_START_RE.search(t or "")), None)
    end_idx = next(
        (i for i in range(n - 1, -1, -1) if _SVC_END_RE.search(texts[i] or "")), None
    )
    out: set[int] = set()
    if start_idx is not None:
        out.update(range(0, start_idx + 1))
    if end_idx is not None and (start_idx is None or end_idx > start_idx):
        out.update(range(end_idx, n))
    for i, t in enumerate(texts):
        if _SVC_PARA_RE.search(t or ""):
            out.add(i)
    return out


def _infer_array_key(items: list[Any]) -> str | None:
    """Ключ контейнера по форме элементов: правки корректора или решения арбитра/проверки."""
    dicts = [x for x in items if isinstance(x, dict)]
    if not dicts:
        return None
    if all("before" in x and "after" in x for x in dicts):
        return "edits"
    if all("id" in x and ("decision" in x or "allow" in x) for x in dicts):
        return "results"
    return None


def _collect_top_level_objects(text: str) -> list[dict[str, Any]]:
    """Все подряд идущие JSON-объекты верхнего уровня (JSON Lines / склеенные объекты)."""
    dec = json.JSONDecoder()
    out: list[dict[str, Any]] = []
    pos = 0
    while True:
        start = text.find("{", pos)
        if start < 0:
            break
        try:
            obj, end = dec.raw_decode(text, start)
        except ValueError:
            break
        if isinstance(obj, dict):
            out.append(obj)
        pos = end
    return out


def _normalize_payload(parsed: Any, array_key: str | None, cleaned: str) -> dict[str, Any] | None:
    """Приводит ответ к виду {array_key: [...]}: принимает массив, одиночный элемент и поток объектов."""
    if isinstance(parsed, list):
        if len(parsed) == 1 and isinstance(parsed[0], dict) and array_key and array_key in parsed[0]:
            return parsed[0]
        key = array_key or _infer_array_key(parsed)
        if key and parsed and all(isinstance(x, dict) for x in parsed):
            return {key: list(parsed)}
        return None
    if isinstance(parsed, dict):
        if array_key and array_key in parsed:
            return parsed
        key = array_key or _infer_array_key([parsed])
        if key and key not in parsed and _infer_array_key([parsed]) == key:
            items = _collect_top_level_objects(cleaned)
            items = [x for x in items if _infer_array_key([x]) == key] or [parsed]
            return {key: items}
        return parsed
    return None


def _try_loads_any(candidate: str) -> Any:
    try:
        return json.loads(candidate)
    except Exception:
        return None


def _extract_outer_array(text: str) -> str | None:
    start = text.find("[")
    if start < 0:
        return None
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
            if ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    return text[start : idx + 1]
    return text[start:]


def repair_and_parse_json(text: str, *, array_key: str | None = None) -> dict[str, Any]:
    """Устойчивый парсер ответов ИИ с автопочинкой типичных сбоев JSON.

    ``array_key`` — ожидаемый ключ списка («edits», «results»). Если модель вернула
    голый массив, одиночный элемент или поток объектов, они оборачиваются в
    ``{array_key: [...]}``, а не теряются (раньше брался только первый объект).
    """
    cleaned = _strip_think_and_fences(text)
    if not cleaned:
        raise json.JSONDecodeError("Пустой ответ от ИИ", "", 0)

    # Голый массив: целиком или внутри пояснительного текста, раньше первого объекта.
    first_brace = cleaned.find("{")
    first_bracket = cleaned.find("[")
    if first_bracket >= 0 and (first_brace < 0 or first_bracket < first_brace):
        arr_src = cleaned if cleaned.startswith("[") else _extract_outer_array(cleaned)
        if arr_src:
            for cand in (
                arr_src,
                _TRAILING_COMMA_RE.sub(r"\1", arr_src),
                _TRAILING_COMMA_RE.sub(r"\1", _escape_raw_newlines_in_strings(arr_src)),
                _close_truncated_json(
                    _TRAILING_COMMA_RE.sub(r"\1", _escape_raw_newlines_in_strings(arr_src))
                ),
            ):
                loaded = _try_loads_any(cand)
                if isinstance(loaded, list):
                    norm = _normalize_payload(loaded, array_key, cleaned)
                    if norm is not None:
                        return norm
                    break

    res = _try_loads_dict(cleaned)
    if res is not None:
        return _normalize_payload(res, array_key, cleaned) or res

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
            return _normalize_payload(res, array_key, cleaned) or res

    # Fallback для Python-подобных словарей с одинарными кавычками
    if "'" in extracted and "{" in extracted:
        py_cand = extracted.replace(": true", ": True").replace(": false", ": False").replace(": null", ": None")
        try:
            lit = ast.literal_eval(py_cand)
            if isinstance(lit, dict):
                return _normalize_payload(lit, array_key, cleaned) or lit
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


def proofread_schema(categories):
    return {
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
                            "enum": list(categories),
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
