# -*- coding: utf-8 -*-
"""Безопасное чтение исходного EPUB-архива (ZIP) без распаковки на диск."""

from __future__ import annotations

import hashlib
import posixpath
import zipfile
from pathlib import Path
from urllib.parse import unquote

from lxml import etree

from .._staging import win_long_path
from .errors import ERROR, WARNING, ImportIssue, NativeEpubError

_FONT_OBFUSCATION = (
    "http://www.idpf.org/2008/embedding",
    "http://ns.adobe.com/pdf/enc#RC",
)


MAX_MEMBER_BYTES = 256 * 1024 * 1024    # один распакованный файл
MAX_TOTAL_BYTES = 1024 * 1024 * 1024    # весь архив после распаковки


def _names_are_unflagged_utf8(zf: zipfile.ZipFile) -> bool:
    """Все не-ASCII имена без флага UTF-8 при перекодировании из cp437 дают валидный UTF-8."""
    seen = False
    for info in zf.infolist():
        if info.flag_bits & 0x800 or info.filename.isascii():
            continue
        try:
            info.filename.encode("cp437").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            return False
        seen = True
    return seen


def check_archive_size(zf: zipfile.ZipFile) -> None:
    """Apply the same limits before reading members in either EPUB pipeline."""
    total = sum(i.file_size for i in zf.infolist())
    if total > MAX_TOTAL_BYTES or any(i.file_size > MAX_MEMBER_BYTES for i in zf.infolist()):
        raise NativeEpubError(ImportIssue("too_big", ERROR, detail=str(total)))


def safe_xml_parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True, recover=False, huge_tree=False)


def is_unsafe_name(name: str) -> bool:
    """Имя члена архива выходит за корень или абсолютное (zip-slip)."""
    n = str(name or "").replace("\\", "/")
    if not n or n.startswith("/") or (len(n) > 1 and n[1] == ":"):
        return True
    return ".." in n.split("/")


def check_epub_drm(zf: zipfile.ZipFile, *, names_lower: dict[str, list[str]] | None = None) -> None:
    """Проверяет META-INF/encryption.xml: допускается только обфускация шрифтов."""
    if names_lower is None:
        names_lower = {}
        for info in zf.infolist():
            names_lower.setdefault(info.filename.lower(), []).append(info.filename)
    cands = names_lower.get("meta-inf/encryption.xml", [])
    enc = cands[0] if len(cands) == 1 else ""
    if not enc:
        return
    try:
        root = etree.fromstring(zf.read(enc), safe_xml_parser())
    except Exception:
        raise NativeEpubError(ImportIssue("drm", ERROR, enc, "unreadable"))
    datas = list(root.iter("{*}EncryptedData"))
    if not datas:
        raise NativeEpubError(ImportIssue("drm", ERROR, enc, "empty"))
    for data in datas:
        if data.find("{*}EncryptionMethod") is None:
            raise NativeEpubError(ImportIssue("drm", ERROR, enc, "missing EncryptionMethod"))
    for method in root.iter("{*}EncryptionMethod"):
        alg = (method.get("Algorithm") or "").strip()
        if alg not in _FONT_OBFUSCATION:
            raise NativeEpubError(ImportIssue("drm", ERROR, enc, alg))


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(win_long_path(path), "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class EpubArchive:
    """Только чтение. Порядок и метаданные членов запоминаются для бережной пересборки."""

    def __init__(self, path: Path, zf: zipfile.ZipFile, sha256: str):
        self.path = Path(path)
        self._zf = zf
        self.sha256 = sha256
        self.issues: list[ImportIssue] = []
        self.infos: dict[str, zipfile.ZipInfo] = {}
        self.names: list[str] = []
        for info in zf.infolist():
            if info.filename in self.infos:
                self.issues.append(ImportIssue("duplicate_member", WARNING, info.filename))
                continue
            if is_unsafe_name(info.filename):
                self.issues.append(ImportIssue("unsafe_path", WARNING, info.filename))
            self.infos[info.filename] = info
            self.names.append(info.filename)
        self._lower: dict[str, list[str]] = {}
        for n in self.names:
            self._lower.setdefault(n.lower(), []).append(n)
        self.comment: bytes = zf.comment or b""

    # -- открытие -------------------------------------------------------------------
    @classmethod
    def open(cls, path: Path | str) -> "EpubArchive":
        p = win_long_path(path)
        try:
            sha = file_sha256(p)
            zf = zipfile.ZipFile(p)
            if _names_are_unflagged_utf8(zf):
                # Имена в UTF-8 без флага 0x800: Python прочитал бы их как cp437 и при
                # сборке записал бы «кашу» вместо настоящих имён — читаем как читалки.
                zf.close()
                zf = zipfile.ZipFile(p, metadata_encoding="utf-8")
        except (zipfile.BadZipFile, OSError, NotImplementedError) as exc:
            raise NativeEpubError(ImportIssue("not_zip", ERROR, detail=type(exc).__name__)) from exc
        try:
            check_archive_size(zf)
        except NativeEpubError:
            zf.close()
            raise
        arch = cls(p, zf, sha)
        dup = next((i for i in arch.issues if i.code == "duplicate_member"), None)
        if dup is not None:
            # Читалки берут разные экземпляры повторяющегося файла: какой из них «настоящий»,
            # неизвестно, поэтому без пересборки такую книгу не трогаем.
            arch.close()
            raise NativeEpubError(ImportIssue("duplicate_member", ERROR, dup.member))
        try:
            arch._check_drm()
        except Exception:
            arch.close()
            raise
        return arch

    def close(self) -> None:
        try:
            self._zf.close()
        except Exception:
            pass

    def __enter__(self) -> "EpubArchive":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- чтение ---------------------------------------------------------------------
    def read(self, name: str) -> bytes:
        return self._zf.read(self.infos[name])

    def find(self, name: str) -> str | None:
        """Точное имя члена; иначе регистронезависимое, если оно однозначно."""
        if name in self.infos:
            return name
        cands = self._lower.get(str(name or "").lower(), [])
        return cands[0] if len(cands) == 1 else None

    def resolve(self, base_dir: str, href: str) -> str | None:
        """Член архива по относительной ссылке; ``None``, если ссылка пуста, внешняя или выходит за корень."""
        raw = str(href or "").split("#", 1)[0].split("?", 1)[0]
        clean = unquote(raw).strip().replace("\\", "/")
        if not clean or "://" in clean or clean.startswith(("data:", "mailto:")) or (len(clean) > 1 and clean[1] == ":"):
            if len(clean) > 1 and clean[1] == ":":
                self.issues.append(ImportIssue("unsafe_path", WARNING, str(href)))
            return None
        joined = clean.lstrip("/") if clean.startswith("/") else posixpath.join(base_dir or "", clean)
        norm = posixpath.normpath(joined)
        if norm in (".", "") or norm.startswith("../") or norm == "..":
            self.issues.append(ImportIssue("unsafe_path", WARNING, str(href)))
            return None
        return self.find(norm)

    # -- DRM ------------------------------------------------------------------------
    def _check_drm(self) -> None:
        check_epub_drm(self._zf, names_lower=self._lower)

    # -- OPF ------------------------------------------------------------------------
    @property
    def opf_member(self) -> str:
        cached = getattr(self, "_opf_cache", None)
        if cached is None:
            cached = self._find_opf()
            self._opf_cache = cached
        return cached

    def _find_opf(self) -> str:
        container = self.find("META-INF/container.xml")
        if container:
            try:
                root = etree.fromstring(self.read(container), safe_xml_parser())
                cands = [rf.get("full-path") or "" for rf in root.iter("{*}rootfile")]
                typed = [rf.get("full-path") or "" for rf in root.iter("{*}rootfile")
                         if (rf.get("media-type") or "") == "application/oebps-package+xml"]
                for full in typed + cands:
                    member = self.resolve("", full) if full else None
                    if member:
                        return member
            except Exception as exc:
                self.issues.append(ImportIssue("container_fallback", WARNING, container, type(exc).__name__))
        else:
            self.issues.append(ImportIssue("container_missing", WARNING))
        opfs = [n for n in self.names if n.lower().endswith(".opf") and not is_unsafe_name(n)]
        if not opfs:
            raise NativeEpubError(ImportIssue("opf_missing", ERROR))
        if container:
            self.issues.append(ImportIssue("container_fallback", WARNING, opfs[0]))
        return opfs[0]
