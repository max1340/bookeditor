"""Чистый разбор CHANGELOG.md (формат Keep a Changelog): без webview/HTTP/tkinter.

Используется «Что нового» после обновления и сборкой заметок GitHub Release:
``python studio_v2/app/core/changelog.py 2.6.3 release-notes.md``.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

_HEADING_RE = re.compile(r"^##\s+\[?v?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)\]?\s*(?:[-—–]\s*(.+?))?\s*$", re.M)
_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$")


def version_key(version: str) -> tuple[int, int, int, int] | None:
    m = _SEMVER_RE.match(str(version or "").strip())
    if not m:
        return None
    # Предрелиз (-rc.1) старше обычного релиза того же номера.
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), 0 if m.group(4) else 1)


def find_changelog_path() -> Path | None:
    """CHANGELOG.md рядом с исходниками или в каталоге PyInstaller (_MEIPASS)."""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "CHANGELOG.md")
    candidates.append(Path(__file__).resolve().parents[3] / "CHANGELOG.md")
    for path in candidates:
        if path.is_file():
            return path
    return None


def read_changelog() -> str:
    path = find_changelog_path()
    if path is None:
        return ""
    try:
        return path.read_text(encoding="utf-8-sig")
    except OSError:
        return ""


def parse_sections(text: str) -> list[dict]:
    """Список секций ``{version, date, body}`` в порядке файла (новые сверху)."""
    text = str(text or "").replace("\r\n", "\n")
    matches = list(_HEADING_RE.finditer(text))
    out: list[dict] = []
    for idx, m in enumerate(matches):
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        out.append({
            "version": m.group(1),
            "date": (m.group(2) or "").strip(),
            "body": text[m.end():end].strip(),
        })
    return out


def section_for_version(text: str, version: str) -> str:
    want = version_key(version)
    for sec in parse_sections(text):
        if want is not None and version_key(sec["version"]) == want:
            return sec["body"]
    return ""


def notes_between(text: str, last_seen: str, current: str, limit: int = 3) -> str:
    """Markdown с секциями строго новее ``last_seen`` и не новее ``current`` (не больше ``limit``)."""
    low, high = version_key(last_seen), version_key(current)
    if high is None:
        return ""
    parts: list[str] = []
    for sec in parse_sections(text):
        key = version_key(sec["version"])
        if key is None or key > high or (low is not None and key <= low):
            continue
        if not sec["body"]:
            continue
        parts.append(f"## v{sec['version']}\n\n{sec['body']}")
        if len(parts) >= limit:
            break
    return "\n\n".join(parts)


def _main(argv: list[str]) -> int:
    if len(argv) < 3:
        print("usage: changelog.py <version> <out.md>", file=sys.stderr)
        return 2
    body = section_for_version(read_changelog(), argv[1])
    if not body:
        print(f"В CHANGELOG.md нет секции для {argv[1]}", file=sys.stderr)
        return 1
    Path(argv[2]).write_text(body + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
