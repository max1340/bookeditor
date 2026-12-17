# -*- coding: utf-8 -*-
"""Проблемы импорта и ошибки нативного контура EPUB → EPUB."""

from __future__ import annotations

from dataclasses import dataclass

from ...i18n import tr

ERROR = "error"
WARNING = "warning"


@dataclass(frozen=True)
class ImportIssue:
    """Одна проблема при чтении EPUB (код + серьёзность + где именно)."""

    code: str
    severity: str = WARNING
    member: str = ""
    detail: str = ""

    def text(self, lang: str = "ru") -> str:
        base = tr(f"epub.issue.{self.code}", lang)
        if base == f"epub.issue.{self.code}":  # нет перевода — показываем код
            base = self.code
        tail = " · ".join(x for x in (self.member, self.detail) if x)
        return f"{base} ({tail})" if tail else base

    def to_dict(self) -> dict:
        return {"code": self.code, "severity": self.severity, "member": self.member, "detail": self.detail}


class NativeEpubError(Exception):
    """EPUB нельзя обработать нативно; ``issues`` — что именно не так."""

    def __init__(self, issues, message: str = ""):
        if isinstance(issues, ImportIssue):
            issues = (issues,)
        self.issues: tuple[ImportIssue, ...] = tuple(issues)
        self.code = next((i.code for i in self.issues if i.severity == ERROR), self.issues[0].code if self.issues else "")
        super().__init__(message or (self.issues[0].text() if self.issues else "EPUB error"))
