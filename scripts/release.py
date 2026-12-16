# -*- coding: utf-8 -*-
"""Автоматический скрипт коммита и выпуска релиза FB2 Repair Studio.

Читает заметки из RELEASE_NOTES.md, обновляет APP_VERSION в studio_v2/app/core/config.py,
вставляет секцию в CHANGELOG.md, пересобирает installer/whatsnew.iss,
прогоняет тесты, делает коммит, ставит тег vX.Y.Z и пушит в origin.
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "studio_v2" / "app" / "core" / "config.py"
CHANGELOG_PATH = ROOT / "CHANGELOG.md"
DEFAULT_NOTES_PATH = ROOT / "RELEASE_NOTES.md"
WHATSNEW_SCRIPT = ROOT / "installer" / "make_whatsnew.py"

SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
VERSION_LINE_RE = re.compile(r'^(APP_VERSION\s*=\s*["\'])(\d+\.\d+\.\d+)(["\']\s*)$', re.M)
REPO_LINE_RE = re.compile(r'^GITHUB_REPO\s*=\s*["\']([^"\']+)["\']', re.M)
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)

NOTES_TEMPLATE = """<!-- Заполните заметки для следующего релиза и запустите:
     python scripts/release.py --bump patch -m "Release summary"
     (или укажите точную версию: python scripts/release.py 2.10.4) -->

### Новое
- 

### Исправлено
- 
"""


def _run(cmd: list[str], *, check: bool = True, capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        cwd=str(ROOT),
        check=check,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=capture,
    )


def _read_config() -> tuple[str, str]:
    text = CONFIG_PATH.read_text(encoding="utf-8")
    m_ver = VERSION_LINE_RE.search(text)
    if not m_ver:
        raise RuntimeError(f"Не найден APP_VERSION в {CONFIG_PATH}")
    m_repo = REPO_LINE_RE.search(text)
    repo = m_repo.group(1) if m_repo else "max1340/bookeditor"
    return m_ver.group(2), repo


def _bump_version(current: str, part: str) -> str:
    m = SEMVER_RE.match(current)
    if not m:
        raise RuntimeError(f"Некорректная текущая версия: {current}")
    major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def _clean_notes(raw: str) -> str:
    no_comments = HTML_COMMENT_RE.sub("", raw)
    lines = [ln.rstrip() for ln in no_comments.splitlines()]
    # Убираем пустые строки по краям
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines).strip()


def _tag_exists(tag: str) -> bool:
    res = _run(["git", "rev-parse", "-q", "--verify", f"refs/tags/{tag}"], check=False, capture=True)
    return res.returncode == 0


def _update_config_version(new_version: str) -> None:
    text = CONFIG_PATH.read_text(encoding="utf-8")
    updated, count = VERSION_LINE_RE.subn(rf"\g<1>{new_version}\g<3>", text, count=1)
    if count != 1:
        raise RuntimeError(f"Не удалось обновить APP_VERSION в {CONFIG_PATH}")
    CONFIG_PATH.write_text(updated, encoding="utf-8")


def _insert_changelog(version: str, notes: str) -> bool:
    text = CHANGELOG_PATH.read_text(encoding="utf-8")
    header = f"## [{version}]"
    if header in text:
        return False
    today = dt.date.today().isoformat()
    section = f"## [{version}] - {today}\n\n{notes}\n\n"
    m = re.search(r"^## \[", text, flags=re.M)
    if m:
        idx = m.start()
        updated = text[:idx] + section + text[idx:]
    else:
        updated = text.rstrip() + "\n\n" + section
    CHANGELOG_PATH.write_text(updated, encoding="utf-8")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Автоматический коммит и выпуск релиза FB2 Repair Studio.")
    parser.add_argument("version", nargs="?", help="Целевая версия SemVer (например, 2.10.3).")
    parser.add_argument("--bump", choices=("patch", "minor", "major"), help="Автоувеличение версии от текущей.")
    parser.add_argument("--notes", default=str(DEFAULT_NOTES_PATH), help="Путь к файлу заметок (по умолчанию RELEASE_NOTES.md).")
    parser.add_argument("-m", "--message", default="", help="Сообщение коммита (по умолчанию 'Release vX.Y.Z').")
    parser.add_argument("--add", nargs="*", default=[], help="Дополнительные новые файлы для git add.")
    parser.add_argument("--full-tests", action="store_true", help="Прогнать весь набор pytest вместо быстрого теста установщика.")
    parser.add_argument("--skip-tests", action="store_true", help="Пропустить запуск тестов.")
    parser.add_argument("--no-push", action="store_true", help="Не делать git push после коммита и тега.")
    parser.add_argument("--dry-run", action="store_true", help="Показать план действий без изменения файлов и git.")
    args = parser.parse_args(argv)

    if args.version and args.bump:
        parser.error("Нельзя указывать одновременно позиционную версию и --bump.")
    if not args.version and not args.bump:
        parser.error("Укажите версию (например, 2.10.3) или --bump {patch,minor,major}.")

    current_version, github_repo = _read_config()
    target_version = args.version or _bump_version(current_version, args.bump)
    if not SEMVER_RE.match(target_version):
        print(f"Ошибка: версия '{target_version}' должна быть в формате X.Y.Z.", file=sys.stderr)
        return 2

    tag = f"v{target_version}"
    if _tag_exists(tag):
        print(f"Ошибка: тег {tag} уже существует в git.", file=sys.stderr)
        return 2

    changelog_text = CHANGELOG_PATH.read_text(encoding="utf-8")
    already_in_changelog = f"## [{target_version}]" in changelog_text
    notes_path = Path(args.notes)
    if not notes_path.is_absolute():
        notes_path = ROOT / notes_path

    notes = ""
    if notes_path.exists():
        notes = _clean_notes(notes_path.read_text(encoding="utf-8"))

    if not already_in_changelog and not notes:
        print(
            f"Ошибка: файл заметок пуст ({notes_path}).\n"
            "Заполните RELEASE_NOTES.md перед запуском или добавьте секцию в CHANGELOG.md.",
            file=sys.stderr,
        )
        return 2

    commit_msg = args.message.strip() or f"Release {tag}"

    if args.dry_run:
        print(f"[dry-run] Текущая версия: {current_version} -> Новая: {target_version} (тег {tag})")
        print(f"[dry-run] Коммит: {commit_msg}")
        print(f"[dry-run] Дополнительные файлы (--add): {args.add or 'нет'}")
        if already_in_changelog:
            print(f"[dry-run] Секция {target_version} уже есть в CHANGELOG.md.")
        else:
            print(f"[dry-run] Вставит в CHANGELOG.md:\n## [{target_version}] - {dt.date.today().isoformat()}\n\n{notes}\n")
        return 0

    _update_config_version(target_version)
    if not already_in_changelog:
        _insert_changelog(target_version, notes)

    _run([sys.executable, str(WHATSNEW_SCRIPT), "--version", target_version])

    if not args.skip_tests:
        if args.full_tests:
            _run([sys.executable, "-m", "pytest", "-q", "--tb=short"])
        else:
            _run([sys.executable, "-m", "pytest", "studio_v2/tests/test_installer_shell.py", "-q", "--tb=short"])

    _run(["git", "add", "-u"])
    if args.add:
        _run(["git", "add", *args.add])

    staged = _run(["git", "diff", "--cached", "--name-only"], capture=True).stdout.strip()
    if not staged:
        print("Нет изменений для коммита.", file=sys.stderr)
        return 1

    _run(["git", "commit", "-m", commit_msg])
    _run(["git", "tag", tag])

    if not args.no_push:
        _run(["git", "push", "origin", "HEAD"])
        _run(["git", "push", "origin", tag])

    if notes_path.resolve() == DEFAULT_NOTES_PATH.resolve():
        DEFAULT_NOTES_PATH.write_text(NOTES_TEMPLATE, encoding="utf-8")

    sha = _run(["git", "rev-parse", "--short", "HEAD"], capture=True).stdout.strip()
    print(f"\nРелиз {tag} готов (коммит {sha}).")
    print(f"Actions: https://github.com/{github_repo}/actions")
    print(f"Release: https://github.com/{github_repo}/releases/tag/{tag}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
