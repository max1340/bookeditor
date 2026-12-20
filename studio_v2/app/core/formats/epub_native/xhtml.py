# -*- coding: utf-8 -*-
"""Токенизатор XHTML/HTML и точечная замена текста без пересборки разметки.

Документ не парсится в дерево и не сериализуется заново: мы находим текстовые
узлы листовых блоков по смещениям в исходной строке и заменяем только их.
Теги, атрибуты, классы, ссылки, сноски, комментарии и пробельное форматирование
вне изменённых символов остаются побайтно прежними.
"""

from __future__ import annotations

import difflib
import html
import re
from dataclasses import dataclass, field

from .errors import WARNING, ImportIssue

BLOCK_TAGS = frozenset({
    "p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "dt", "dd", "blockquote",
    "figcaption", "caption", "td", "th", "div",
})
SKIP_TAGS = frozenset({"head", "script", "style", "svg", "math", "pre", "nav", "template"})
VOID_TAGS = frozenset({
    "br", "img", "hr", "meta", "link", "input", "col", "area", "base", "wbr",
    "source", "embed", "param", "track",
})
PROTECTED_TAGS = frozenset({"a", "code", "kbd", "samp", "ruby", "rt", "rp"})
_SKIP_EPUB_TYPES = {"toc", "landmarks", "page-list", "loi", "lot", "lov"}
_IMPLICIT_CLOSE = {"p": {"p"}, "li": {"li"}, "dt": {"dt", "dd"}, "dd": {"dt", "dd"}}
_WS = " \t\r\n\f"

_TOKEN = re.compile(
    r"<!--.*?-->|<!\[CDATA\[.*?\]\]>|<\?.*?\?>|<![^>]*>"
    r"|<(/?)([A-Za-z][\w:.\-]*)((?:\"[^\"]*\"|'[^']*'|[^>\"'])*)>",
    re.S,
)
_ENTITY = re.compile(r"&(#[0-9]+|#[xX][0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]*);")
_EPUB_TYPE = re.compile(r"""epub:type\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_ID_ATTR = re.compile(r"(?:^|\s)(?:xml:)?id\s*=", re.I)


# ---------------------------------------------------------------------------
# Кодировка
# ---------------------------------------------------------------------------

def decode_document(raw: bytes) -> tuple[str, str, list[ImportIssue]]:
    """(текст, кодировка, замечания). Кодировку берём из BOM / XML-декларации / meta; иначе utf-8 → cp1251."""
    issues: list[ImportIssue] = []
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), "utf-8-sig", issues
    for bom, enc in ((b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
        if raw.startswith(bom):
            # Оставляем BOM символом в строке, чтобы encode(enc) сохранил порядок байтов.
            return raw.decode(enc), enc, issues
    head = raw[:1024]
    m = re.match(rb'\s*<\?xml[^>]*encoding=["\']([\w.\-]+)["\']', head)
    if m is None:
        # Без объявления в XML-декларации XHTML — это UTF-8 по правилам XML. Пробуем строго UTF-8,
        # и только если не подошло, верим <meta charset> (он часто врёт в «перекодированных» книгах).
        try:
            return raw.decode("utf-8"), "utf-8", issues
        except UnicodeDecodeError:
            m = re.search(rb'<meta[^>]+charset=["\']?([\w.\-]+)', head, re.I)
    if m:
        enc = m.group(1).decode("ascii").lower()
        try:
            return raw.decode(enc), enc, issues
        except (UnicodeDecodeError, LookupError):
            pass
    try:
        return raw.decode("utf-8"), "utf-8", issues
    except UnicodeDecodeError:
        issues.append(ImportIssue("encoding_guess", WARNING, detail="cp1251"))
        return raw.decode("cp1251", errors="replace"), "cp1251", issues


def encode_text(text: str, encoding: str) -> str:
    """Экранирует ``& < >`` и заменяет символы, которых нет в кодировке документа, числовыми ссылками."""
    out = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    if encoding.startswith(("utf", "UTF")):
        return out
    res: list[str] = []
    for ch in out:
        try:
            ch.encode(encoding)
            res.append(ch)
        except (UnicodeEncodeError, LookupError):
            res.append(f"&#x{ord(ch):X};")
    return "".join(res)


# ---------------------------------------------------------------------------
# Дерево элементов (только границы)
# ---------------------------------------------------------------------------

@dataclass
class _El:
    tag: str
    start: int
    open_end: int
    attrs: str
    parent: "_El | None" = None
    close_start: int = -1
    end: int = -1
    children: list["_El"] = field(default_factory=list)
    skip: bool = False
    closed: bool = False


def _build_tree(doc: str) -> list[_El]:
    """Плоский список элементов (в порядке открытия) с границами."""
    root = _El("#root", 0, 0, "")
    stack: list[_El] = [root]
    elements: list[_El] = []
    for m in _TOKEN.finditer(doc):
        closing, tag, attrs = m.group(1), m.group(2), m.group(3)
        if tag is None:
            continue
        name = tag.lower()
        if closing:
            for i in range(len(stack) - 1, 0, -1):
                if stack[i].tag == name:
                    for el in stack[i + 1:]:  # вложенные незакрытые — закрываются неявно
                        el.close_start = el.end = m.start()
                        el.closed = True
                    stack[i].close_start, stack[i].end, stack[i].closed = m.start(), m.end(), True
                    del stack[i:]
                    break
            continue
        # неявное закрытие <p>, <li>, <dt>/<dd>
        implied = _IMPLICIT_CLOSE.get(name)
        if implied:
            for i in range(len(stack) - 1, 0, -1):
                if stack[i].tag in implied:
                    for el in stack[i:][::-1]:
                        el.close_start = el.end = m.start()
                        el.closed = True
                    del stack[i:]
                    break
                if stack[i].tag in BLOCK_TAGS | {"ul", "ol", "table", "section", "body"}:
                    break
        self_closing = attrs.rstrip().endswith("/")
        el = _El(name, m.start(), m.end(), attrs, parent=stack[-1])
        et = _EPUB_TYPE.search(attrs)
        if name in SKIP_TAGS or (et and _SKIP_EPUB_TYPES & set((et.group(1) or et.group(2) or "").lower().split())):
            el.skip = True
        stack[-1].children.append(el)
        elements.append(el)
        if name in VOID_TAGS or self_closing:
            el.close_start = el.end = m.end()
            el.closed = True
        else:
            stack.append(el)
    for el in stack[1:]:  # не закрытые до конца документа
        el.close_start = el.end = len(doc)
    return elements


def _in_skip(el: _El) -> bool:
    cur: _El | None = el
    while cur is not None:
        if cur.skip:
            return True
        cur = cur.parent
    return False


# ---------------------------------------------------------------------------
# Блоки и слоты
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TextSlot:
    start: int
    end: int
    raw: str
    protected: bool


@dataclass(frozen=True, slots=True)
class CharRef:
    ch: str
    slot: int | None  # None — виртуальный символ (<br/>), править нельзя
    rs: int
    re: int


@dataclass
class Block:
    ordinal: int
    tag: str
    open_start: int
    open_end: int
    close_start: int
    close_end: int
    attrs: str
    has_id: bool
    parent_key: int
    slots: list[TextSlot]
    _parts: list[int | CharRef]  # индексы слотов и виртуальные <br/>
    text: str

    @property
    def chars(self) -> list[CharRef]:
        """Посимвольная карта нужна только на время переноса правки."""
        chars = []
        for part in self._parts:
            if isinstance(part, int):
                slot = self.slots[part]
                chars.extend(_decode_chars(slot.raw, slot.start, part))
            else:
                chars.append(part)
        return _trim(_collapse(chars))


def _decode_entity(m: re.Match) -> str:
    name = m.group(1)
    if not name.startswith("#") and (name + ";") not in html.entities.html5:
        return m.group(0)
    return html.unescape(m.group(0))


def _decode_chars(raw: str, base: int, slot_idx: int) -> list[CharRef]:
    out: list[CharRef] = []
    pos = 0
    for m in _ENTITY.finditer(raw):
        for k in range(pos, m.start()):
            out.append(CharRef(raw[k], slot_idx, base + k, base + k + 1))
        dec = _decode_entity(m)
        # Даже у неизвестной сущности весь литерал — один неделимый диапазон.
        for ch in dec:
            out.append(CharRef(ch, slot_idx, base + m.start(), base + m.end()))
        pos = m.end()
    for k in range(pos, len(raw)):
        out.append(CharRef(raw[k], slot_idx, base + k, base + k + 1))
    return out


def _collapse(chars: list[CharRef]) -> list[CharRef]:
    out: list[CharRef] = []
    run: list[CharRef] = []

    def flush() -> None:
        if run:
            out.append(CharRef(" ", run[0].slot, run[0].rs, run[-1].re))
            run.clear()

    for c in chars:
        if c.ch in _WS and c.slot is not None:
            if run and run[-1].slot != c.slot:
                flush()
            run.append(c)
        else:
            flush()
            out.append(c)
    flush()
    return out


def _scan_block(doc: str, el: _El) -> tuple[list[TextSlot], list[int | CharRef], str]:
    slots: list[TextSlot] = []
    parts: list[int | CharRef] = []
    text: list[str] = []
    stack: list[tuple[str, bool]] = []  # (тег, skip)
    pos = el.open_end
    inner_end = el.close_start
    ancestor = el.parent
    while ancestor is not None and ancestor.tag not in PROTECTED_TAGS:
        ancestor = ancestor.parent

    def add_text(a: int, b: int) -> None:
        if b <= a:
            return
        if any(s for _t, s in stack):
            return
        protected = ancestor is not None or any(t in PROTECTED_TAGS for t, _s in stack)
        raw = doc[a:b]
        idx = len(slots)
        slots.append(TextSlot(a, b, raw, protected))
        parts.append(idx)
        text.append(re.sub(r"[ \t\r\n\f]+", " ", _ENTITY.sub(_decode_entity, raw)))

    for m in _TOKEN.finditer(doc, el.open_end, inner_end):
        add_text(pos, m.start())
        pos = m.end()
        tag = m.group(2)
        if tag is None:
            continue
        name, closing, attrs = tag.lower(), m.group(1), m.group(3)
        if closing:
            for i in range(len(stack) - 1, -1, -1):
                if stack[i][0] == name:
                    del stack[i:]
                    break
        elif name == "br":
            parts.append(CharRef("\n", None, m.start(), m.end()))
            text.append("\n")
        elif name in VOID_TAGS or attrs.rstrip().endswith("/"):
            continue
        else:
            stack.append((name, name in SKIP_TAGS))
    add_text(pos, inner_end)
    return slots, parts, "".join(text).strip(" \n")


def _trim(chars: list[CharRef]) -> list[CharRef]:
    a, b = 0, len(chars)
    while a < b and chars[a].ch in (" ", "\n") :
        a += 1
    while b > a and chars[b - 1].ch in (" ", "\n"):
        b -= 1
    return chars[a:b]


def extract_blocks(doc: str) -> list[Block]:
    """Листовые текстовые блоки документа в порядке чтения (с текстом, слотами и привязкой символов)."""
    elements = _build_tree(doc)
    block_set = [e for e in elements if e.tag in BLOCK_TAGS and not _in_skip(e)]
    ids = {id(e) for e in block_set}

    def has_block_descendant(e: _El) -> bool:
        stack = list(e.children)
        while stack:
            c = stack.pop()
            if id(c) in ids:
                return True
            if not c.skip:
                stack.extend(c.children)
        return False

    blocks: list[Block] = []
    for el in block_set:
        if has_block_descendant(el):
            continue
        slots, parts, text = _scan_block(doc, el)
        if not text.strip():
            continue
        blocks.append(Block(
            ordinal=len(blocks), tag=el.tag, open_start=el.start, open_end=el.open_end,
            close_start=el.close_start, close_end=el.end, attrs=el.attrs,
            has_id=bool(_ID_ATTR.search(el.attrs)), parent_key=id(el.parent) if el.parent else 0,
            slots=slots, _parts=parts, text=text,
        ))
    return blocks


# ---------------------------------------------------------------------------
# Патч блока
# ---------------------------------------------------------------------------

@dataclass
class PatchPlan:
    patches: list[tuple[int, int, str]] = field(default_factory=list)
    reason: str = ""
    retained: str | None = None

    @property
    def ok(self) -> bool:
        return not self.reason


def _changes(old: str, new: str, start: int, end: int, new_end: int):
    """Фиксируем общие границы слов, чтобы совпадение букв не склеило соседние замены."""
    left, right = old[start:end], new[start:new_end]
    if max(len(left), len(right)) <= 16384:
        a, b = re.split(r"(\s+)", left), re.split(r"(\s+)", right)
        if (len(a) > 1 and a[1::2] == b[1::2]
                and sum(x != y for x, y in zip(a, b)) > 1):
            i = j = start
            for x, y in zip(a, b):
                if x != y:
                    matcher = difflib.SequenceMatcher(None, x, y, autojunk=max(len(x), len(y)) > 1024)
                    for tag, u, v, w, z in matcher.get_opcodes():
                        if tag != "equal":
                            yield tag, u + i, v + i, w + j, z + j
                i += len(x)
                j += len(y)
            return
    matcher = difflib.SequenceMatcher(None, left, right, autojunk=max(end, new_end) - start > 1024)
    for tag, u, v, w, z in matcher.get_opcodes():
        if tag != "equal":
            yield tag, u + start, v + start, w + start, z + start


def plan_patch(block: Block, new_text: str, *, encoding: str = "utf-8") -> PatchPlan:
    """Планирует независимые замены. При конфликте retained содержит безопасный текст."""
    old = block.text
    if new_text == old:
        return PatchPlan()
    # На длинных повторах полный поиск совпадений квадратичен. Отсекаем
    # неизменные края и включаем фильтр частых символов для больших остатков.
    start, end, new_end = 0, len(old), len(new_text)
    if max(end, new_end) > 1024:
        while start < min(end, new_end) and old[start] == new_text[start]:
            start += 1
        while end > start and new_end > start and old[end - 1] == new_text[new_end - 1]:
            end -= 1
            new_end -= 1
    groups = []
    for op in _changes(old, new_text, start, end, new_end):
        # Не оставляем полуслово, если одна замена распалась на несколько операций.
        if groups:
            gap = old[groups[-1][-1][2]:op[1]]
            if gap and gap.isalnum():
                groups[-1].append(op)
                continue
        groups.append([op])

    patches = []
    rejected = []
    chars = block.chars
    for group in groups:
        part = _plan_group(block, chars, new_text, encoding, group)
        if part.ok:
            patches.extend(part.patches)
        else:
            rejected.append((group[0][3], group[-1][4],
                             old[group[0][1]:group[-1][2]], part.reason))
    if not rejected:
        return PatchPlan(patches)
    parts = []
    cursor = 0
    for left, right, original, _ in rejected:
        parts.extend((new_text[cursor:left], original))
        cursor = right
    parts.append(new_text[cursor:])
    return PatchPlan(patches, rejected[0][3], "".join(parts))


def _plan_group(block: Block, cs: list[CharRef], new_text: str, encoding: str, group: list) -> PatchPlan:
    old = block.text
    patches = []

    def cuts_entity(i: int) -> bool:
        """Граница перед символом ``i`` проходит внутри сущности, раскрытой в несколько символов."""
        return (0 < i < len(cs) and cs[i - 1].slot is not None
                and (cs[i - 1].rs, cs[i - 1].re) == (cs[i].rs, cs[i].re) and cs[i].re - cs[i].rs > 1)

    for tag, i1, i2, j1, j2 in group:
        if cuts_entity(i1) or cuts_entity(i2):
            return PatchPlan(reason="crosses_markup")
        new_seg = new_text[j1:j2]
        if (i2 > i1 and not new_seg.strip()
                and all(c.ch in (" ", "\n") for c in cs[i1:i2])
                and any(c.ch == "\n" and c.slot is None for c in cs[i1:i2])):
            # Конвейер склеивает пробельные символы: перенос строки <br/> превращается в пробел.
            # Тег остаётся как есть — это не правка текста.
            continue
        repl = encode_text(new_seg, encoding)
        if i2 > i1:  # замена или удаление: все символы в одном изменяемом слоте
            # A diff can delete the first dots in <i>morning.</i>....
            # Shift an equivalent deletion to the right, preserving the styled
            # period. Never shift through a link, note, or partial entity.
            if (tag == "delete" and old[i1:i2] == "." * (i2 - i1)
                    and i2 < len(cs) and old[i2] == "." and new_text[j1:j1 + 1] == "."
                    and cs[i1].slot != cs[i2 - 1].slot and cs[i1].slot is not None
                    and not block.slots[cs[i1].slot].protected
                    and not cuts_entity(i1 + 1) and not cuts_entity(i2 + 1)):
                i1 += 1
                i2 += 1
            span = cs[i1:i2]
            slot = span[0].slot
            if slot is None or any(c.slot != slot for c in span):
                # Однозначное соответствие символов внутри слова сохраняет
                # положение каждого тега. Не переносим границы наугад.
                if (len(span) != len(new_seg) or not old[i1:i2].isalpha()
                        or not new_seg.isalpha() or any(c.slot is None for c in span)):
                    return PatchPlan(reason="crosses_markup")
                if any(block.slots[c.slot].protected for c in span):
                    return PatchPlan(reason="protected")
                if any(cuts_entity(i) for i in range(i1 + 1, i2)):
                    return PatchPlan(reason="crosses_markup")
                patches.extend((c.rs, c.re, encode_text(ch, encoding)) for c, ch in zip(span, new_seg))
                continue
            if block.slots[slot].protected:
                return PatchPlan(reason="protected")
            patches.append((span[0].rs, span[-1].re, repl))
            continue
        # вставка: после символа слева, иначе перед символом справа
        left = cs[i1 - 1] if i1 > 0 else None
        right = cs[i1] if i1 < len(cs) else None
        if left is not None and left.slot is not None and not block.slots[left.slot].protected:
            patches.append((left.re, left.re, repl))
        elif right is not None and right.slot is not None and not block.slots[right.slot].protected:
            patches.append((right.rs, right.rs, repl))
        else:
            return PatchPlan(reason="protected")
    return PatchPlan(patches=patches)


def apply_patches(doc: str, patches: list[tuple[int, int, str]]) -> str:
    """Применяет непересекающиеся правки ``(start, end, text)``."""
    ordered = sorted(patches, key=lambda p: (p[0], p[1]))
    parts = []
    pos = 0
    for start, end, repl in ordered:
        if start < pos:
            raise ValueError("overlapping patches")
        if not start <= end <= len(doc):
            raise ValueError("invalid patch range")
        parts.append(doc[pos:start])
        parts.append(repl)
        pos = end
    parts.append(doc[pos:])
    return "".join(parts)


def tag_skeleton(doc: str) -> list[str]:
    """Последовательность тегов документа — для проверки, что разметка не изменилась."""
    return [m.group(0) for m in _TOKEN.finditer(doc) if m.group(2) is not None]
