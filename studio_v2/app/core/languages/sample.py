"""Определение языка книги по ограниченному образцу текста (для очереди, без полного разбора).

Читает не больше ~64 КБ на книгу, поэтому добавление большой пачки файлов не замедляется.
Поддержаны EPUB, HTML, TXT, DOCX, RTF; FB2 разбирает сама очередь.
"""
from __future__ import annotations

import html as _html
import re
import zipfile
from pathlib import Path

from .base import detect_language

_LIMIT = 65536
_TAG = re.compile(r"<[^>]+>")
_SKIP_NAMES = ("nav", "toc", "cover", "titlepage", "copyright", "license")


def _strip_markup(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", " ", raw)
    return _html.unescape(" ".join(_TAG.sub(" ", raw).split()))


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig",):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    meta = re.search(rb"""charset\s*=\s*["']?([\w-]+)""", data[:2048], re.I)
    for enc in ([meta[1].decode("ascii", "ignore")] if meta else []) + ["cp1251"]:
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def _rtf_text(data: bytes) -> str:
    raw = data.decode("latin-1")
    raw = re.sub(r"\\u(-?\d+)\??", lambda m: chr(int(m[1]) % 65536), raw)
    raw = re.sub(r"\\'([0-9a-fA-F]{2})", lambda m: bytes([int(m[1], 16)]).decode("cp1251", "replace"), raw)
    raw = re.sub(r"\\[a-zA-Z]+-?\d* ?", " ", raw)
    return " ".join(re.sub(r"[{}\\]", " ", raw).split())


def _epub_text(path: Path) -> str:
    out: list[str] = []
    budget = _LIMIT
    with zipfile.ZipFile(path, "r") as zf:
        names = [n for n in zf.namelist() if n.lower().endswith((".xhtml", ".html", ".htm"))]
        names.sort(key=lambda n: (any(s in Path(n).stem.lower() for s in _SKIP_NAMES), n))
        for name in names[:12]:
            if budget <= 0:
                break
            with zf.open(name) as fh:
                chunk = fh.read(min(budget, 24576))
            budget -= len(chunk)
            out.append(_strip_markup(_decode(chunk)))
    return " ".join(out)


def sample_book_language(path: Path | str, ext_kind: str) -> str:
    """Код языка ('ru', 'en', ...) по образцу текста или ``''``, если определить не удалось."""
    p = Path(str(path))
    suffix = p.suffix.lower()
    try:
        if ext_kind == "epub":
            text = _epub_text(p)
        elif ext_kind == "docx":
            with zipfile.ZipFile(p, "r") as zf, zf.open("word/document.xml") as fh:
                xml = fh.read(_LIMIT * 4).decode("utf-8", "replace")
            text = " ".join(re.findall(r"<w:t\b[^>]*>([^<]*)</w:t>", xml))
        elif suffix == ".rtf":
            with open(p, "rb") as fh:
                text = _rtf_text(fh.read(_LIMIT))
        elif suffix in (".html", ".htm", ".xhtml"):
            with open(p, "rb") as fh:
                text = _strip_markup(_decode(fh.read(_LIMIT)))
        elif suffix == ".txt":
            with open(p, "rb") as fh:
                text = _decode(fh.read(_LIMIT))
        else:
            return ""
    except Exception:
        return ""
    code = detect_language(text[:50000]) if text.strip() else "und"
    return "" if code in ("", "und") else code
