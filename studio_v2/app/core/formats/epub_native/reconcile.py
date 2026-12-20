# -*- coding: utf-8 -*-
"""Сверка проекции с исходным EPUB: какие текстовые узлы и поля OPF изменились."""

from __future__ import annotations

from dataclasses import dataclass, field

from lxml import etree

from .archive import EpubArchive
from .errors import ERROR, WARNING, ImportIssue, NativeEpubError
from .opf import OpfData, is_placeholder
from .projection import (
    ATTR_MERGED, ATTR_REF, ATTR_SIG, F, creator_changes, make_ref, make_sig, opf_meta_view,
    projectable, projected_authors, root_meta_view,
)
from .xhtml import Block, decode_document, extract_blocks, plan_patch


@dataclass
class SkippedEdit:
    ref: str
    chapter: str
    reason: str            # crosses_markup | protected | merge_unsafe | removed
    before: str = ""
    after: str = ""
    restore: tuple[tuple[str, str], ...] = ()   # (ref, text) блоков, которые склейка убрала из проекции
    after_ref: str = ""    # для removed: ref предыдущего блока документа (куда вернуть абзац)
    section_index: int = -1


@dataclass
class DocPatch:
    member: str
    encoding: str
    text: str
    patches: list[tuple[int, int, str]] = field(default_factory=list)
    removed: list[tuple[int, int]] = field(default_factory=list)


@dataclass
class ReconcileResult:
    docs: list[DocPatch] = field(default_factory=list)
    skipped: list[SkippedEdit] = field(default_factory=list)
    changed_blocks: int = 0
    merged_blocks: int = 0
    meta_changes: dict = field(default_factory=dict)
    creators: list[str] | None = None
    issues: list[ImportIssue] = field(default_factory=list)


def p_text(p) -> str:
    return "".join(p.itertext())


def _chapter(p) -> str:
    sec = p.getparent()
    while sec is not None and sec.tag != f"{F}section":
        sec = sec.getparent()
    if sec is None:
        return ""
    title = sec.find(f"{F}title")
    return " ".join("".join(title.itertext()).split())[:80] if title is not None else ""


def _merge_ok(doc: str, a: Block, rights: list[Block]) -> bool:
    prev = a
    for b in rights:
        if b.tag != a.tag or b.parent_key != a.parent_key or b.has_id:
            return False
        if len(b.slots) != 1 or b.slots[0].protected or "<" in doc[b.open_end:b.close_start]:
            return False
        if doc[prev.close_end:b.open_start].strip():
            return False
        prev = b
    return True


def _check_projection(section, idx: int, ordered: list[Block]):
    """Ссылки идут в порядке главы, склейка занимает непрерывный диапазон без повторов."""
    positions = {make_ref(idx, b.ordinal): i for i, b in enumerate(ordered)}
    by_ref = {}
    merged_left = {}
    merged_right = set()
    cursor = 0
    for p in section.iterchildren(f"{F}p"):
        ref = p.get(ATTR_REF)
        pos = positions.get(ref, -1)
        if pos < cursor:
            raise NativeEpubError(ImportIssue("projection_broken", ERROR, ref or p_text(p)[:40]))
        by_ref[ref] = p
        cursor = pos + 1
        raw = p.get(ATTR_MERGED)
        if raw is not None:
            rights = raw.split(",")
            for right in rights:
                if positions.get(right) != cursor:
                    raise NativeEpubError(ImportIssue("projection_broken", ERROR, right))
                cursor += 1
            merged_left[ref] = rights
            merged_right.update(rights)
    return by_ref, merged_left, merged_right


def review_blocks(archive: EpubArchive, opf: OpfData, refs: set[str]) -> dict[str, Block]:
    """Загружает только главы с ещё не применёнными предложениями."""
    docs = {ref.partition(".")[0] for ref in refs}
    blocks = {}
    for idx, item in enumerate(opf.spine):
        if str(idx) not in docs:
            continue
        text, _, _ = decode_document(archive.read(item.member))
        for block in extract_blocks(text):
            ref = make_ref(idx, block.ordinal)
            if ref in refs and projectable(block):
                blocks[ref] = block
    return blocks


def reconcile(archive: EpubArchive, opf: OpfData, root, *, fallback_title: str = "") -> ReconcileResult:
    res = ReconcileResult()
    sig = (root.get(ATTR_SIG) or "").strip()
    if sig and sig != make_sig(archive.sha256):
        raise NativeEpubError(ImportIssue("projection_stale", ERROR))
    sections = root.findall(f"{F}body/{F}section")
    parents = set(sections)
    bound = False
    for el in root.iter():
        if ATTR_REF in el.attrib or ATTR_MERGED in el.attrib:
            if el.tag != f"{F}p" or el.getparent() not in parents:
                raise NativeEpubError(ImportIssue("projection_broken", ERROR))
            bound = True
    if not bound:
        raise NativeEpubError(ImportIssue("projection_unbound", ERROR))

    section_index = 0
    for idx, item in enumerate(opf.spine):
        try:
            text, enc, _ = decode_document(archive.read(item.member))
            ordered = [b for b in extract_blocks(text) if projectable(b)]
        except Exception as exc:
            res.issues.append(ImportIssue("doc_unreadable", WARNING, item.member, type(exc).__name__))
            continue
        if not ordered:
            continue
        if section_index >= len(sections):
            raise NativeEpubError(ImportIssue("projection_broken", ERROR))
        by_ref, merged_left, merged_right = _check_projection(sections[section_index], idx, ordered)
        section_index += 1
        prev = ""
        dp = DocPatch(item.member, enc, text)
        for pos, b in enumerate(ordered):
            ref = make_ref(idx, b.ordinal)
            if ref in merged_right:
                continue
            p = by_ref.get(ref)
            if p is None:
                res.skipped.append(SkippedEdit(ref, "", "removed", b.text, "", after_ref=prev,
                                               section_index=section_index - 1))
                prev = ref
                continue
            prev = ref
            new = p_text(p)
            rights_refs = merged_left.get(ref)
            if rights_refs:
                rights = ordered[pos + 1:pos + 1 + len(rights_refs)]
                plan = plan_patch(b, new, encoding=enc) if _merge_ok(text, b, rights) else None
                if plan is None or not plan.ok:
                    prev = rights_refs[-1]  # после отката правые абзацы снова появятся
                    res.skipped.append(SkippedEdit(
                        ref, _chapter(p), "merge_unsafe", b.text, new,
                        restore=tuple((make_ref(idx, r.ordinal), r.text) for r in rights),
                    ))
                    continue
                dp.patches.extend(plan.patches)
                dp.patches.append((b.close_end, rights[-1].close_end, ""))
                dp.removed.append((b.close_end, rights[-1].close_end))
                res.changed_blocks += 1
                res.merged_blocks += len(rights)
                continue
            if new == b.text:
                continue
            plan = plan_patch(b, new, encoding=enc)
            if not plan.ok:
                # Откат в проекции заменяет только конфликтные фрагменты.
                retained = plan.retained if plan.retained is not None else b.text
                res.skipped.append(SkippedEdit(ref, _chapter(p), plan.reason, retained, new))
            if not plan.patches:
                continue
            dp.patches.extend(plan.patches)
            res.changed_blocks += 1
        if dp.patches:
            res.docs.append(dp)
    if section_index != len(sections):
        raise NativeEpubError(ImportIssue("projection_broken", ERROR))

    # метаданные: пишем только то, что явно изменено относительно проекции
    base = opf_meta_view(opf, fallback_title)
    cur = root_meta_view(root)
    if cur["title"] and cur["title"] != base["title"] and not is_placeholder(cur["title"]):
        res.meta_changes["title"] = cur["title"]
    if cur["annotation"] and cur["annotation"] != base["annotation"] and not is_placeholder(cur["annotation"]):
        res.meta_changes["description"] = cur["annotation"]
    if cur["series"] != base["series"]:
        res.meta_changes["series"] = cur["series"]
    # В старых черновиках в список авторов попадали также редакторы и переводчики.
    # Не считаем неизменённый список из такого черновика запросом на переименование.
    if cur["authors"] != base["authors"] and cur["authors"] != projected_authors(opf, include_other_roles=True):
        res.creators = creator_changes(opf, base["authors"], cur["authors"])
    return res


def revert_skipped(root, skipped: list[SkippedEdit]) -> int:
    """Возвращает в проекции исходный текст непереносимых правок, чтобы экран = итоговому файлу."""
    by_ref = {p.get(ATTR_REF): p for p in root.iter(f"{F}p") if p.get(ATTR_REF)}
    sections = root.findall(f"{F}body/{F}section")
    n = 0
    for sk in skipped:
        p = by_ref.get(sk.ref)
        if sk.reason == "removed":
            # абзац удалили в редакторе: в EPUB он остаётся, возвращаем его и на экран
            if p is not None:
                continue
            np_ = etree.Element(f"{F}p")
            np_.set(ATTR_REF, sk.ref)
            np_.text = sk.before
            anchor = by_ref.get(sk.after_ref)
            if anchor is not None:
                anchor.addnext(np_)
            elif 0 <= sk.section_index < len(sections):
                section = sections[sk.section_index]
                first = section.find(f"{F}p")
                if first is None:
                    section.append(np_)
                else:
                    first.addprevious(np_)
            else:
                first = next((q for r, q in by_ref.items() if r.split(".")[0] == sk.ref.split(".")[0]), None)
                if first is None:
                    continue
                first.addprevious(np_)
            by_ref[sk.ref] = np_
            n += 1
            continue
        if p is None:
            continue
        for child in list(p):
            p.remove(child)
        p.text = sk.before
        if ATTR_MERGED in p.attrib:
            del p.attrib[ATTR_MERGED]
        anchor = p
        for r_ref, r_text in sk.restore:
            if r_ref in by_ref:
                continue
            np_ = etree.Element(f"{F}p")
            np_.set(ATTR_REF, r_ref)
            np_.text = r_text
            anchor.addnext(np_)
            by_ref[r_ref] = np_
            anchor = np_
        n += 1
    return n
