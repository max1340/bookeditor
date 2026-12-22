# -*- coding: utf-8 -*-
"""Текст книги для экрана чтения: блоки с начертанием, содержание, сноски и картинки.

Ответ ``from_fb2`` и ``from_epub`` одинаков:

- ``blocks`` — ``{"k": вид, "t": текст, "s": отметки, ...}``. Виды: ``p`` абзац, ``h`` заголовок (``l`` —
  уровень), ``sub`` подзаголовок, ``v`` строка стихов, ``epi`` эпиграф, ``cite`` цитата, ``by`` подпись,
  ``li`` пункт списка (``l`` — вложенность), ``pre`` моноширинный текст, ``row`` строка таблицы,
  ``img`` картинка (``f``, ``w``, ``h``), ``hr`` черта, ``e`` пустая строка. ``a`` — выравнивание: ``c`` или ``r``;
- отметка — ``[начало, конец, вид, значение?]``: ``i``, ``b``, ``x`` зачёркнуто, ``sup``, ``sub``, ``m`` моноширинный,
  ``g`` картинка в строке, ``n`` сноска, ``a`` ссылка внутри книги, ``u`` внешняя ссылка;
- ``starts`` — блоки, с которых начинаются новые страницы; ``toc`` — ``[название, уровень, блок]``;
- ``targets`` — куда ведут ссылки, ``notes`` — диапазоны блоков сносок; ``main`` — где кончается сам текст;
- ``p`` у блока — ``[номер абзаца, начало]``: какие абзацы движка в нём стоят. По номеру абзац можно исправить,
  -1 — нельзя. По этим номерам ``spots`` находит в тексте место каждой правки.

Начало и конец отметок считаются в единицах UTF-16, как в строках Kotlin.
"""

from __future__ import annotations

import base64
import bisect
import binascii
import difflib
import html
import io
import posixpath
import re
import zlib
from pathlib import Path

from lxml import etree

OBJECT = "\ufffc"           # место картинки внутри строки
MAX_CHAPTER = 120_000       # длинный текст без глав делим сами, иначе его долго раскладывать по страницам

_WS = re.compile(r"[ \t\r\n\f]+")
_CHAPTER = re.compile(r"^((глава|часть|книга|том|chapter|part|book)\s*\S+|[\divxlc]+)$", re.I)
_NOTE_MARK = re.compile(r"^[\[({]?\s*(\d{1,4}|\*{1,4}|[a-zа-яё])\s*[\])}]?$", re.I)


def _units(text: str) -> int:
    return len(text) if text.isascii() or max(text) < "\U00010000" else len(text.encode("utf-16-le")) // 2


def _lname(el) -> str:
    return el.tag.rpartition("}")[2].lower() if isinstance(el.tag, str) else ""


def _attr(el, name: str) -> str:
    """Значение атрибута независимо от пространства имён: ссылки пишут и как ``l:href``, и как ``xlink:href``."""
    return next((v for k, v in el.attrib.items() if k.rpartition("}")[2].lower() == name), "").strip()


class _Images:
    """Складывает картинки книги в папку; лишние, от прошлой книги, убирает."""

    def __init__(self, folder: Path):
        self._folder = folder
        self._known: dict[str, dict | None] = {}

    def put(self, key: str, load) -> dict | None:
        if key not in self._known:
            try:
                self._known[key] = self._save(load())
            except Exception:  # одна испорченная картинка не мешает читать книгу
                self._known[key] = None
        return self._known[key]

    def _save(self, data: bytes) -> dict:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            width, height = im.size
        self._folder.mkdir(parents=True, exist_ok=True)
        target = self._folder / f"{zlib.crc32(data):08x}-{len(data)}"
        if not target.is_file() or target.stat().st_size != len(data):
            target.write_bytes(data)
        return {"f": str(target), "w": width, "h": height}

    def sweep(self) -> None:
        used = {Path(i["f"]).name for i in self._known.values() if i}
        if self._folder.is_dir():
            for old in self._folder.iterdir():
                if old.name not in used:
                    old.unlink(missing_ok=True)


class _Text:
    """Текст одного блока: пробелы сжаты, начертание хранится отметками."""

    def __init__(self):
        self._out: list[str] = []
        self._spans: list[list] = []
        self._open: list[list] = []
        self._last = " "
        self.size = 0

    def add(self, text: str | None, *, keep: bool = False) -> None:
        if not text:
            return
        if not keep:
            text = _WS.sub(" ", text)
            if self._last in " \n":
                # Отступ, набранный в начале абзаца неразрывными пробелами, не нужен: его рисует страница.
                text = text.lstrip(" " if self.size else " \u00a0\u2003\u3000")
        if text:
            self._out.append(text)
            self._last = text[-1]
            self.size += _units(text)

    def begin(self, *mark) -> None:
        self._open.append([self.size, *mark])

    def end(self) -> None:
        start, *mark = self._open.pop()
        if self.size > start:
            self._spans.append([start, self.size, *mark])

    def take(self) -> tuple[str, list[list]]:
        """Отдаёт накопленный текст. Незакрытые отметки продолжатся в следующем блоке."""
        for start, *mark in self._open:
            if self.size > start:
                self._spans.append([start, self.size, *mark])
        text = "".join(self._out).rstrip(" \n")
        size = _units(text) if text else 0
        spans = [[a, min(b, size), *mark] for a, b, *mark in self._spans if a < size]
        self._out, self._spans, self._last, self.size = [], [], " ", 0
        self._open = [[0, *mark] for _, *mark in self._open]
        spans = [s for i, s in enumerate(spans) if s not in spans[:i]]
        return text, sorted(spans, key=lambda s: (s[0], -s[1]))


class _Flow:
    """Собирает блоки книги по порядку чтения."""

    def __init__(self, images: _Images):
        self.images = images
        self.blocks: list[dict] = []
        self.starts: list[int] = []
        self.anchors: dict[str, int] = {}
        self.ranges: dict[str, tuple[int, int]] = {}
        self.toc: list[list] = []
        self.text = _Text()

    def anchor(self, name: str) -> None:
        if name:
            self.anchors.setdefault(name, len(self.blocks))

    def start(self) -> None:
        if self.blocks and self.starts[-1:] != [len(self.blocks)]:
            self.starts.append(len(self.blocks))

    def only_headings(self) -> bool:
        """На новой странице пока только заголовки: «Часть первая», за ней сразу «Глава 1»."""
        since = self.blocks[self.starts[-1] if self.starts else 0:]
        return bool(since) and all(b["k"] in ("h", "e") and b.get("l", 1) for b in since)

    def gap(self) -> None:
        if self.blocks and self.blocks[-1]["k"] != "e":
            self.blocks.append({"k": "e"})

    def image(self, found: dict | None) -> None:
        """Картинка внутри текста: если кроме неё в абзаце ничего нет, станет отдельным блоком."""
        if found:
            self.text.begin("g", found)
            self.text.add(OBJECT, keep=True)
            self.text.end()

    def flush(self, kind: str = "p", **extra) -> None:
        text, spans = self.text.take()
        if not text:
            return
        if not text.replace(OBJECT, "").strip():
            self.blocks += [{"k": "img", **s[3]} for s in spans if s[2] == "g"]
            return
        block = {"k": kind, "t": text, **{k: v for k, v in extra.items() if v or (k == "l" and kind == "h")}}
        if spans:
            block["s"] = spans
        self.blocks.append(block)


def _result(flow: _Flow, *, title: str, lang: str, main: int | None = None) -> dict:
    """Связывает ссылки с блоками и дописывает недостающее содержание."""
    blocks = flow.blocks
    count = len(blocks)
    if len(flow.toc) < 2:
        heads = [[_title(b["t"]), max(0, b.get("l", 1) - 1), i] for i, b in enumerate(blocks[:main]) if b["k"] == "h"]
        flow.toc = heads if len(heads) > len(flow.toc) else flow.toc
    targets: dict[str, int] = {}
    notes: dict[str, list[int]] = {}
    for i, block in enumerate(blocks):
        spans = []
        for span in block.get("s", ()):
            if span[2] in ("a", "n"):
                name = span[3]
                at = flow.anchors.get(name)
                if at is None or at >= count:
                    continue
                if name in flow.ranges:
                    span[2] = "n"
                    notes[name] = list(flow.ranges[name])
                elif at > i and (span[2] == "n" or _NOTE_MARK.match(_cut(block["t"], span[0], span[1]).strip())):
                    span[2] = "n"
                    notes[name] = [at, at + 1]
                else:
                    span[2] = "a"
                    targets[name] = at
            spans.append(span)
        if spans:
            block["s"] = spans
        else:
            block.pop("s", None)
    _widen_notes(blocks, notes, set(flow.ranges), flow.starts)
    flow.images.sweep()
    return {
        "ok": True, "title": title, "lang": lang, "blocks": blocks, "starts": _split_long(blocks, flow.starts),
        "toc": flow.toc, "targets": targets, "notes": notes, "main": count if main is None else main,
    }


def spots(blocks: list[dict], edits: list[dict]) -> list[list]:
    """Места правок: ``[правка, блок, абзац, [[начало, конец], ...]]``.

    У правки: ``id``, ``p`` — номер абзаца, ``now`` — что стоит в тексте сейчас, ``other`` — другой вариант,
    ``at`` — с какого знака абзаца начинается ``now``. Диапазоны нужны только спорным, у остальных ``now`` пуст.
    """
    homes: dict[int, tuple[int, int, int | None]] = {}
    for i, block in enumerate(blocks):
        lines = block.get("p", ())
        for n, (number, start) in enumerate(lines):
            if number >= 0:
                homes[number] = (i, start, lines[n + 1][1] if n + 1 < len(lines) else None)
    out = []
    for e in edits:
        home = homes.get(e["p"])
        if home is None:
            continue
        at, start, end = home
        text = blocks[at]["t"]
        found = _changed(_cut(text, start, _units(text) if end is None else end), e["now"], e["other"], e["at"]) \
            if e["now"] else []
        out.append([e["id"], at, e["p"], [[start + a, start + b] for a, b in found]])
    return out


def _changed(text: str, now: str, other: str, near: int) -> list[list[int]]:
    """Где в ``text`` слова, которыми ``now`` отличается от ``other``. Пробелы в ``now`` и ``other`` сжаты."""
    words = list(re.finditer(r"\S+", text))
    joined, starts = "", []
    for w in words:
        joined += " " if joined else ""
        starts.append(len(joined))
        joined += w[0]
    places = [m.start() for m in re.finditer(f"(?={re.escape(now)})", joined)]
    if not places:
        return []
    begin = min(places, key=lambda a: abs(a - near))

    def back(at: int) -> int:
        """Знак ``joined`` → знак ``text``, в единицах UTF-16."""
        k = bisect.bisect_right(starts, at) - 1
        head = text[:words[k].start() + at - starts[k]]
        return _units(head) if head else 0

    mine = list(re.finditer(r"\S+", now))
    out: list[list[int]] = []
    matcher = difflib.SequenceMatcher(None, [m[0] for m in mine], other.split(), autojunk=False)
    for op, a, b, _, _ in matcher.get_opcodes():
        if op == "equal":
            continue
        if a == b:  # здесь слово только добавится: подчёркиваем соседнее
            a, b = max(a - 1, 0), max(a, 1)
        span = [back(begin + mine[a].start()), back(begin + mine[b - 1].end() - 1) + 1]
        if out and span[0] <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], span[1])
        else:
            out.append(span)
    return out


def _cut(text: str, start: int, end: int) -> str:
    return text.encode("utf-16-le")[start * 2:end * 2].decode("utf-16-le", "ignore")


def _widen_notes(blocks: list[dict], notes: dict[str, list[int]], exact: set[str], starts: list[int]) -> None:
    """Сноска EPUB тянется до следующей сноски, заголовка или новой главы."""
    stops = {at for at, _ in notes.values()} | set(starts)
    for name, span in notes.items():
        if name in exact:
            continue
        end = span[1]
        while end < len(blocks) and end - span[0] < 12 and end not in stops and blocks[end]["k"] not in ("h", "hr"):
            end += 1
        span[1] = end


def _split_long(blocks: list[dict], starts: list[int]) -> list[int]:
    out, size = [0], 0
    wanted = set(starts)
    for i, block in enumerate(blocks):
        if i and (i in wanted or size > MAX_CHAPTER):
            out.append(i)
            size = 0
        size += len(block.get("t", ""))
    return out


# -- FB2 --------------------------------------------------------------------------------

_FB2_MARKS = {"strong": "b", "emphasis": "i", "strikethrough": "x", "sup": "sup", "sub": "sub", "code": "m"}


def from_fb2(root, folder: Path, paragraphs: list | None = None) -> dict:
    """``root`` — дерево FB2 с картинками, ``folder`` — куда их сложить, ``paragraphs`` — абзацы, которые можно править."""
    flow = _Flow(_Images(folder))
    numbers = {p: i for i, p in enumerate(paragraphs or ())}
    binaries = {el.get("id"): el for el in root.iter() if _lname(el) == "binary" and el.get("id")}

    def picture(el) -> dict | None:
        key = _attr(el, "href").lstrip("#")
        return flow.images.put(key, lambda: _decode64(binaries[key].text))

    def inline(el) -> None:
        flow.text.add(el.text)
        for child in el:
            name = _lname(child)
            href = _attr(child, "href")
            if name == "image":
                flow.image(picture(child))
            elif name == "a" and href:
                if href.startswith("#"):
                    flow.text.begin("n" if _attr(child, "type") == "note" else "a", href[1:])
                else:
                    flow.text.begin("u", href)
                inline(child)
                flow.text.end()
            elif name in _FB2_MARKS:
                flow.text.begin(_FB2_MARKS[name])
                inline(child)
                flow.text.end()
            elif name:
                inline(child)
            flow.text.add(child.tail)

    def flush(kind: str, lines: list, **extra) -> None:
        """``lines`` — абзацы, из которых набран блок, и место каждого в нём."""
        before = len(flow.blocks)
        flow.flush(kind, **extra)
        found = [[numbers.get(el, -1), start] for el, start in lines]
        if len(flow.blocks) > before and flow.blocks[-1].get("t") and any(n >= 0 for n, _ in found):
            flow.blocks[-1]["p"] = found

    def heading(el, level: int, kind: str = "h") -> None:
        """Заголовок из нескольких абзацев — один блок со строками."""
        flow.anchor(el.get("id"))
        lines = []
        for line in [c for c in el if _lname(c) == "p"] or [el]:
            if flow.text.size:
                flow.text.add("\n", keep=True)
            lines.append((line, flow.text.size))
            inline(line)
        flush(kind, lines, l=level)

    def walk(el, depth: int, kind: str, notes: bool) -> None:
        for child in el:
            name = _lname(child)
            if name == "section":
                section(child, depth + 1, notes)
                continue
            flow.anchor(child.get("id") if name else "")
            if name == "title":
                heading(child, depth, "sub" if notes or kind != "p" else "h")
            elif name in ("p", "v"):
                inline(child)
                flush("v" if name == "v" else kind, [(child, 0)])
            elif name == "subtitle":
                inline(child)
                flow.flush("sub")
            elif name in ("text-author", "date"):
                inline(child)
                flow.flush("by")
            elif name == "epigraph":
                walk(child, depth, "epi", notes)
            elif name == "cite":
                walk(child, depth, "cite", notes)
            elif name == "poem":
                flow.gap()
                walk(child, depth, kind if kind != "p" else "v", notes)
                flow.gap()
            elif name == "stanza":
                walk(child, depth, kind, notes)
                flow.gap()
            elif name == "empty-line":
                flow.gap()
            elif name == "image":
                flow.image(picture(child))
                flow.flush()
            elif name == "table":
                for row in child:
                    cells = [c for c in row if _lname(c) in ("td", "th")]
                    for i, cell in enumerate(cells):
                        if i:
                            flow.text.add(" | ", keep=True)
                        inline(cell)
                    flow.flush("row")
            elif name == "annotation":
                walk(child, depth, "cite", notes)

    def section(el, depth: int, notes: bool) -> None:
        title = next((c for c in el if _lname(c) == "title"), None)
        begin = len(flow.blocks)
        if title is not None and not notes and depth <= 3:
            if not flow.only_headings():
                flow.start()
            begin = len(flow.blocks)
        flow.anchor(el.get("id"))
        walk(el, depth, "p", notes)
        if notes:
            if el.get("id") and len(flow.blocks) > begin:
                flow.ranges[el.get("id")] = (begin, len(flow.blocks))
        elif title is not None and len(flow.blocks) > begin and flow.blocks[begin]["k"] == "h":
            flow.toc.append([_title(flow.blocks[begin]["t"]), depth - 1, begin])

    main = None
    for el in root.iter():
        if _lname(el) == "coverpage":
            for image in el:
                if _lname(image) == "image":
                    flow.image(picture(image))
                    flow.flush()
            break
    for i, body in enumerate(c for c in root if _lname(c) == "body"):
        notes = i > 0 and bool(body.get("name"))
        flow.start()
        if notes and main is None:
            main = len(flow.blocks)
        begin = len(flow.blocks)
        slot = len(flow.toc)
        title = next((c for c in body if _lname(c) == "title"), None)
        if title is not None:
            heading(title, 1 if notes else 0)
            body.remove(title)
        if not notes and any(_lname(c) == "section" and any(_lname(t) == "title" for t in c) for c in body) \
                and len(flow.blocks) > begin:
            flow.start()
        walk(body, 0, "p", notes)
        if notes and len(flow.blocks) > begin:
            name = _title(flow.blocks[begin]["t"]) if title is not None and flow.blocks[begin]["k"] == "h" else ""
            flow.toc.insert(slot, [name, 0, begin])
    flow.toc.sort(key=lambda t: t[2])
    return _result(flow, title=_fb2_text(root, "book-title"), lang=_fb2_text(root, "lang"), main=main)


def _title(text: str) -> str:
    """Заголовок в одну строку: «Глава 1» и «Долина» → «Глава 1. Долина»."""
    lines = [line.strip() for line in text.replace(OBJECT, "").split("\n") if line.strip()]
    if len(lines) > 1 and _CHAPTER.match(lines[0]):
        lines[0] += "."
    return " ".join(lines)


def _fb2_text(root, name: str) -> str:
    return next((_WS.sub(" ", "".join(el.itertext())).strip() for el in root.iter() if _lname(el) == name), "")


def _decode64(text: str | None) -> bytes:
    raw = re.sub(rb"[^A-Za-z0-9+/]", b"", (text or "").encode("ascii", "ignore"))
    try:
        return base64.b64decode(raw + b"=" * (-len(raw) % 4))
    except binascii.Error:  # обрезанная картинка: показываем то, что уцелело
        return base64.b64decode(raw[:len(raw) // 4 * 4])


# -- EPUB -------------------------------------------------------------------------------

_BLOCKS = frozenset({
    "p", "div", "section", "article", "aside", "main", "header", "footer", "figure", "figcaption", "center",
    "ul", "ol", "dl", "dt", "dd", "table", "thead", "tbody", "tfoot", "caption", "address", "body", "details", "summary",
})
_SKIP = frozenset({"head", "script", "style", "template", "nav", "math", "audio", "video", "iframe", "object", "rt", "rp"})
_HTML_MARKS = {
    "b": "b", "strong": "b", "i": "i", "em": "i", "cite": "i", "dfn": "i", "var": "i", "s": "x", "strike": "x", "del": "x",
    "sup": "sup", "sub": "sub", "code": "m", "kbd": "m", "samp": "m", "tt": "m",
}
_VOID = "area|base|br|col|embed|hr|img|input|link|meta|param|source|track|wbr"
_SELF_CLOSED = re.compile(rf"<(?!(?:{_VOID})\b)([A-Za-z][\w:.\-]*)((?:\"[^\"]*\"|'[^']*'|[^>\"'])*?)/>", re.I)
_DOCTYPE = re.compile(r"<!DOCTYPE[^>\[]*(?:\[.*?\]\s*)?>", re.S | re.I)
_ENTITY = re.compile(r"&([A-Za-z][A-Za-z0-9]*);")
_KEY = re.compile(rf"[\s{OBJECT}]+")
_XML_NAMES = {"amp", "lt", "gt", "quot", "apos"}


def from_epub(path, folder: Path, projection: str = "", paragraphs: list | None = None) -> dict:
    """Читает EPUB вместе с оформлением.

    ``projection`` — текст книги после принятых правок, ``paragraphs`` — его абзацы: ``(метка, текст)``.
    """
    from app.core.formats.epub_native.archive import EpubArchive
    from app.core.formats.epub_native.opf import parse_opf
    from app.core.formats.epub_native.reconcile import reconcile
    from app.core.formats.epub_native.writer import _parse_projection
    from app.core.formats.epub_native.xhtml import apply_patches, decode_document

    with EpubArchive.open(path) as arch:
        opf = parse_opf(arch)
        edited = {}
        if projection:
            for doc in reconcile(arch, opf, _parse_projection(projection)).docs:
                edited[doc.member] = apply_patches(doc.text, doc.patches)
        flow = _Flow(_Images(folder))
        toc = _epub_toc(arch, opf)
        heads = {(member, frag) for _, _, member, frag in toc}
        if opf.cover_member:
            flow.image(flow.images.put(opf.cover_member, lambda: arch.read(opf.cover_member)))
            flow.flush()
        chapters: dict[str, list[tuple[int, str]]] = {}
        for number, (ref, text) in enumerate(paragraphs or ()):
            if ref:
                chapters.setdefault(ref.partition(".")[0], []).append((number, _KEY.sub("", text)))
        for order, item in enumerate(opf.spine):
            if item.member == opf.nav_member:
                continue
            try:
                text = edited.get(item.member) or decode_document(arch.read(item.member))[0]
                root = _parse_html(text)
            except Exception:  # глава, которую не прочитать, не мешает остальным
                continue
            flow.start()
            begin = len(flow.blocks)
            flow.anchor(item.member)
            _Chapter(arch, flow, item.member, root, heads).run()
            _number(flow.blocks[begin:], chapters.get(str(order), []))
            if begin == 1 and flow.blocks[0]["k"] == "img" and flow.blocks[1:] == flow.blocks[:1]:
                flow.blocks.pop()  # страница с той же обложкой
        for title, level, member, frag in toc:
            at = flow.anchors.get(f"{member}#{frag}" if frag else member, flow.anchors.get(member))
            if at is not None and at < len(flow.blocks):
                flow.toc.append([title, level, at])
        flow.starts = [i for i in flow.starts if i < len(flow.blocks)]
        lang = (opf.metadata.language or "").strip()
        return _result(flow, title=" ".join((opf.metadata.title or "").split()), lang=lang)


def _number(blocks: list[dict], paragraphs: list[tuple[int, str]]) -> None:
    """Сопоставляет блоки главы с абзацами движка: порядок у них один, а текст должен совпасть без пробелов."""
    waiting: dict[str, list[int]] = {}
    for at, (_, key) in enumerate(paragraphs):
        waiting.setdefault(key, []).append(at)
    passed = -1
    for block in blocks:
        text = block.get("t")
        if not text:
            continue
        start = text.find("\u00a0") + 1 if block["k"] == "li" else 0  # метку пункта ставим мы сами
        at = next((a for a in waiting.get(_KEY.sub("", text[start:]), ()) if a > passed), None)
        if at is not None:
            passed = at
            block["p"] = [[paragraphs[at][0], start]]


def _parse_html(text: str):
    """Строгий XHTML читаем как XML, остальное — как HTML с ошибками."""
    text = re.sub(r"^\ufeff?\s*<\?xml.*?\?>", "", text, count=1, flags=re.S)
    text = _DOCTYPE.sub("", text, count=1)
    exact = _ENTITY.sub(lambda m: m[0] if m[1] in _XML_NAMES else html.unescape(m[0]), text)
    try:
        return etree.fromstring(exact.encode("utf-8"), etree.XMLParser(resolve_entities=False, no_network=True))
    except etree.XMLSyntaxError:
        loose = _SELF_CLOSED.sub(r"<\1\2></\1>", text)
        parser = etree.HTMLParser(encoding="utf-8", no_network=True)
        return etree.fromstring(loose.encode("utf-8"), parser)


def _epub_toc(arch, opf) -> list[tuple[str, int, str, str]]:
    """Содержание издателя: (название, уровень, файл, якорь)."""
    out: list[tuple[str, int, str, str]] = []

    def put(label, level: int, base: str, href: str) -> None:
        member = arch.resolve(base, href)
        label = " ".join(label.split())
        if member and label:
            out.append((label, level, member, _fragment(href)))

    def nav_list(node, level: int, base: str) -> None:
        for li in node:
            if _lname(li) != "li":
                continue
            for child in li:
                if _lname(child) == "a":
                    put("".join(child.itertext()), level, base, child.get("href") or "")
                elif _lname(child) == "ol":
                    nav_list(child, level + 1, base)

    def ncx_points(node, level: int, base: str) -> None:
        for point in node:
            if _lname(point) != "navpoint":
                continue
            label = point.find("{*}navLabel/{*}text")
            content = point.find("{*}content")
            if label is not None and content is not None:
                put("".join(label.itertext()), level, base, content.get("src") or "")
            ncx_points(point, level + 1, base)

    for member in (opf.nav_member, opf.ncx_member):
        if out or not member:
            continue
        try:
            root = _parse_html(arch.read(member).decode("utf-8", "replace"))
        except Exception:
            continue
        base = posixpath.dirname(member)
        for el in root.iter():
            if _lname(el) == "nav" and "toc" in _attr(el, "type").split():
                for ol in el:
                    if _lname(ol) == "ol":
                        nav_list(ol, 0, base)
            elif _lname(el) == "navmap":
                ncx_points(el, 0, base)
    return out


def _fragment(href: str) -> str:
    from urllib.parse import unquote

    return unquote(href.partition("#")[2]).strip()


class _Css:
    """Начертание и выравнивание по простым селекторам: ``p``, ``.класс``, ``p.класс``."""

    _RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
    _MEDIA = re.compile(r"@media[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", re.I)
    _SELECTOR = re.compile(r"^([a-z][\w-]*)?(?:\.([\w-]+))?$", re.I)
    _KEYS = ("font-style", "font-weight", "text-align", "display", "vertical-align", "text-decoration", "white-space")

    def __init__(self, sheets: list[str]):
        self._rules: dict[tuple[str, str], dict[str, str]] = {}
        for sheet in sheets:
            sheet = self._MEDIA.sub("", re.sub(r"/\*.*?\*/", "", sheet, flags=re.S))
            for selectors, body in self._RULE.findall(sheet):
                props = self._props(body)
                for selector in selectors.split(",") if props else ():
                    m = self._SELECTOR.match(selector.strip())
                    if m and (m[1] or m[2]):
                        self._rules.setdefault(((m[1] or "").lower(), m[2] or ""), {}).update(props)

    def _props(self, body: str) -> dict[str, str]:
        out = {}
        for line in body.split(";"):
            key, _, value = line.partition(":")
            key = key.strip().lower()
            if key in self._KEYS or key == "text-decoration-line":
                out["text-decoration" if key == "text-decoration-line" else key] = \
                    value.replace("!important", "").strip().lower()
        return out

    def of(self, el, name: str) -> dict[str, str]:
        classes = (el.get("class") or "").split()
        style = dict(self._rules.get((name, ""), {}))
        for tag in ("", name):
            for cls in classes:
                style.update(self._rules.get((tag, cls), {}))
        if el.get("style"):
            style.update(self._props(el.get("style")))
        return style


class _Chapter:
    """Один файл EPUB: обходит разметку и складывает блоки в ``flow``."""

    def __init__(self, arch, flow: _Flow, member: str, root, heads: set):
        self.arch, self.flow, self.member, self.root, self.heads = arch, flow, member, root, heads
        self.base = posixpath.dirname(member)
        self.css = _Css(self._sheets())
        self.kind, self.extra = "p", {}
        self.quote = False
        self.depth = 0
        self.align = ""
        self.pre = False
        self.bullet = 0

    def _sheets(self) -> list[str]:
        out = []
        for el in self.root.iter():
            name = _lname(el)
            if name == "body":
                break
            if name == "link" and "stylesheet" in (el.get("rel") or "").lower():
                member = self.arch.resolve(self.base, el.get("href") or "")
                if member:
                    out.append(self.arch.read(member).decode("utf-8", "replace"))
            elif name == "style":
                out.append(el.text or "")
        return out

    def run(self) -> None:
        body = next((el for el in self.root.iter() if _lname(el) == "body"), self.root)
        self._id(body)
        self._inside(body)
        self._flush()

    def _flush(self) -> None:
        if self.bullet and self.flow.text.size == self.bullet:
            self.flow.text.take()  # в пункте нет своего текста, только вложенный список
        self.bullet = 0
        kind = "cite" if self.quote and self.kind == "p" else self.kind
        self.flow.flush(kind, a=self.align if kind in ("p", "cite", "h", "sub") else "", **self.extra)

    def _id(self, el) -> None:
        for name in {_attr(el, "id"), el.get("name") if _lname(el) == "a" else ""}:
            if name:
                self.flow.anchor(f"{self.member}#{name}")

    def _inside(self, el) -> None:
        self.flow.text.add(el.text, keep=self.pre)
        for child in el:
            name = _lname(child)
            if name and name not in _SKIP:
                self._element(child, name)
            self.flow.text.add(child.tail, keep=self.pre)

    def _element(self, el, name: str) -> None:
        style = self.css.of(el, name)
        if style.get("display") == "none" or el.get("hidden") is not None:
            return
        level = int(name[1]) if len(name) == 2 and name[0] == "h" and name[1].isdigit() else 0
        if name == "br":
            self.flow.text.add("\n", keep=True)
        elif name == "hr":
            self._flush()
            if self.flow.blocks and self.flow.blocks[-1]["k"] != "hr":
                self.flow.blocks.append({"k": "hr"})
        elif name in ("img", "image"):
            self._id(el)
            member = self.arch.resolve(self.base, _attr(el, "src") or _attr(el, "href"))
            if member:
                self.flow.image(self.flow.images.put(member, lambda: self.arch.read(member)))
        elif level or name in _BLOCKS or name in ("li", "blockquote", "pre", "tr"):
            self._block(el, name, level, style)
        elif name in ("td", "th"):
            if self.flow.text.size:
                self.flow.text.add(" | ", keep=True)
            self._id(el)
            self._styled(el, style)
        else:
            self._id(el)
            self._inline(el, name, style)

    def _block(self, el, name: str, level: int, style: dict) -> None:
        self._flush()
        saved = self.kind, self.extra, self.quote, self.depth, self.align, self.pre
        align = style.get("text-align", "center" if name == "center" else el.get("align", "")).lower()
        if align:
            self.align = {"center": "c", "right": "r", "end": "r"}.get(align, "")
        if level:
            self.kind, self.extra = "h", {"l": level}
            targets = {(self.member, _attr(n, "id")) for n in el.iter() if isinstance(n.tag, str)}
            if targets & self.heads and not self.flow.only_headings():
                self.flow.start()
        elif name in ("ul", "ol"):
            self.depth += 1
        elif name in ("li", "dd"):
            self.kind, self.extra = "li", {"l": self.depth or 1}
        elif name == "tr":
            self.kind, self.extra = "row", {}
        elif name == "blockquote":
            self.quote = True
        elif name == "pre":
            self.kind, self.extra, self.pre = "pre", {}, True
        self._id(el)
        if name == "li":
            self.flow.text.add(self._bullet(el), keep=True)
            self.bullet = self.flow.text.size
        self._styled(el, style)
        self._flush()
        self.kind, self.extra, self.quote, self.depth, self.align, self.pre = saved

    @staticmethod
    def _bullet(el) -> str:
        parent = el.getparent()
        if parent is None or _lname(parent) != "ol":
            return "•\u00a0"
        first = parent.get("start") or "1"
        number = sum(1 for s in el.itersiblings(preceding=True) if _lname(s) == "li")
        return f"{(int(first) if first.isdigit() else 1) + number}.\u00a0"

    def _styled(self, el, style: dict) -> None:
        """Обходит содержимое с начертанием из стилей книги."""
        marks = []
        if style.get("font-style") in ("italic", "oblique"):
            marks.append("i")
        weight = style.get("font-weight", "")
        # Заголовок и так жирный: вторая отметка ничего не изменит.
        if (weight in ("bold", "bolder") or (weight.isdigit() and int(weight) >= 600)) and self.kind != "h":
            marks.append("b")
        if "line-through" in style.get("text-decoration", ""):
            marks.append("x")
        if style.get("vertical-align") in ("super", "sub") and _lname(el) not in _HTML_MARKS:
            marks.append("sup" if style["vertical-align"] == "super" else "sub")
        for mark in marks:
            self.flow.text.begin(mark)
        self._inside(el)
        for _ in marks:
            self.flow.text.end()

    def _inline(self, el, name: str, style: dict) -> None:
        opened = 0
        mark = _HTML_MARKS.get(name)
        if mark and not (mark == "b" and style.get("font-weight") in ("normal", "400")) \
                and not (mark == "i" and style.get("font-style") == "normal"):
            self.flow.text.begin(mark)
            opened += 1
        href = (_attr(el, "href") if name == "a" else "").strip()
        if href:
            if re.match(r"^(https?|mailto):", href, re.I):
                self.flow.text.begin("u", href)
                opened += 1
            else:
                member = self.arch.resolve(self.base, href) if href.partition("#")[0] else self.member
                if member:
                    fragment = _fragment(href)
                    note = "noteref" in f"{_attr(el, 'type')} {_attr(el, 'role')}"
                    self.flow.text.begin("n" if note else "a", f"{member}#{fragment}" if fragment else member)
                    opened += 1
        self._styled(el, style)
        for _ in range(opened):
            self.flow.text.end()
