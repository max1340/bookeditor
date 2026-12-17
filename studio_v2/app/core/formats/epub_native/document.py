# -*- coding: utf-8 -*-
"""NativeEpubDocument: реализация BookDocument для нативного EPUB → EPUB."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any, Iterable

from lxml import etree

from ..base import BookDocument, ParagraphInfo, ValidationResult
from .archive import EpubArchive, file_sha256
from .errors import NativeEpubError
from .opf import OpfData, parse_opf
from .projection import ATTR_REF, F, NativeProjection, build_projection, root_meta_view
from .reconcile import p_text
from .writer import NativeExportResult, write_native_epub


def projection_to_xml(tree) -> str:
    text = etree.tostring(tree, encoding="utf-8", xml_declaration=True, pretty_print=False).decode("utf-8")
    return re.sub(r"^<\?xml[^>]*\?>", '<?xml version="1.0" encoding="utf-8"?>', text, count=1)


class NativeEpubDocument(BookDocument):
    format_id = "epub_native"

    def __init__(self, path: Path, projection: NativeProjection, opf: OpfData, sha256: str):
        self.path = Path(path)
        self.projection = projection
        self.opf = opf
        self.sha256 = sha256

    @classmethod
    def load(cls, path: Path | str) -> "NativeEpubDocument":
        p = Path(path)
        with EpubArchive.open(p) as arch:
            opf = parse_opf(arch)
            if any(i.severity == "error" for i in opf.issues):
                raise NativeEpubError(opf.issues)
            proj = build_projection(arch, opf, fallback_title=p.stem)
            return cls(p, proj, opf, arch.sha256)

    # -- BookDocument ---------------------------------------------------------------
    @property
    def sig(self) -> str:
        return self.projection.sig

    @property
    def issues(self):
        return list(self.projection.issues)

    def projection_xml(self) -> str:
        return projection_to_xml(self.projection.tree)

    def iter_paragraphs(self) -> list[ParagraphInfo]:
        out: list[ParagraphInfo] = []
        for sec in self.projection.tree.getroot().iter(f"{F}section"):
            title = sec.find(f"{F}title")
            chapter = " ".join("".join(title.itertext()).split()) if title is not None else ""
            for p in sec.findall(f"{F}p"):
                out.append(ParagraphInfo(len(out), p_text(p), chapter))
        return out

    def apply_edits(self, edits: Iterable[Any]) -> int:
        paras = [p for p in self.projection.tree.getroot().iter(f"{F}p") if p.get(ATTR_REF)]
        n = 0
        for e in edits:
            d = e if isinstance(e, dict) else e.to_dict()
            idx = d.get("p_idx")
            if isinstance(idx, int) and 0 <= idx < len(paras) and d.get("after") is not None:
                paras[idx].text = str(d["after"])
                n += 1
        return n

    def validate(self) -> ValidationResult:
        try:
            with EpubArchive.open(self.path) as arch:
                parse_opf(arch)
            return ValidationResult(True)
        except NativeEpubError as exc:
            return ValidationResult(False, tuple(i.text() for i in exc.issues))

    def metadata(self) -> dict[str, str]:
        m = root_meta_view(self.projection.tree.getroot())
        first = (m["authors"][0] if m["authors"] else "").split(" ")
        return {
            "title": m["title"], "first_name": " ".join(first[:-1]) if len(first) > 1 else "",
            "last_name": first[-1] if first and first[0] else "", "annotation": m["annotation"],
            "lang": (self.opf.metadata.language or "").split("-")[0],
        }

    def save(self, target: Path | str) -> NativeExportResult:
        return write_native_epub(self.path, self.projection_xml(), target, fallback_title=self.path.stem)


def find_baseline(candidates: Iterable[Path | str], expected_sha: str) -> Path | None:
    """Первый существующий файл, чей SHA-256 совпал с исходным EPUB книги."""
    for c in candidates:
        if not c:
            continue
        p = Path(str(c))
        try:
            if p.is_file() and file_sha256(p) == expected_sha:
                return p
        except OSError:
            continue
    return None


def backup_original(source: Path, expected_sha: str) -> Path:
    """Сохраняет именно прочитанный EPUB, не затирая предыдущие версии .bak."""
    if file_sha256(source) != expected_sha:
        raise OSError("EPUB source changed")
    for suffix in (".bak", f".{expected_sha[:16]}.bak"):
        target = source.with_name(source.name + suffix)
        try:
            dest = target.open("xb")
        except FileExistsError:
            if not target.is_symlink() and find_baseline([target], expected_sha):
                return target
            continue
        try:
            with dest, source.open("rb") as src:
                shutil.copyfileobj(src, dest)
            if file_sha256(target) != expected_sha:
                raise OSError("EPUB backup verification failed")
            return target
        except OSError:
            target.unlink(missing_ok=True)
            raise
    raise OSError("EPUB backup already exists with different content")
