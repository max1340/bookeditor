# -*- coding: utf-8 -*-
"""Нативный контур EPUB → EPUB: правки текста прямо в исходном архиве (см. PLAN-native-epub.md)."""

from .archive import EpubArchive, file_sha256
from .document import NativeEpubDocument, find_baseline, projection_to_xml
from .errors import ImportIssue, NativeEpubError
from .opf import OpfData, parse_opf, patch_opf_metadata
from .projection import ATTR_MERGED, ATTR_REF, EXTRACTOR_VERSION, NATIVE_NS, NativeProjection, build_projection
from .reconcile import SkippedEdit, reconcile, revert_skipped
from .writer import NativeExportResult, write_metadata_only_epub, write_native_epub

__all__ = [
    "ATTR_MERGED", "ATTR_REF", "EXTRACTOR_VERSION", "EpubArchive", "ImportIssue", "NATIVE_NS",
    "NativeEpubDocument", "NativeEpubError", "NativeExportResult", "NativeProjection", "OpfData",
    "SkippedEdit", "build_projection", "file_sha256", "find_baseline", "parse_opf",
    "patch_opf_metadata", "projection_to_xml", "reconcile", "revert_skipped",
    "write_metadata_only_epub", "write_native_epub",
]
