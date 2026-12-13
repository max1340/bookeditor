# -*- coding: utf-8 -*-
"""OTA-обновления через GitHub Releases для FB2 Repair Studio v2 (Windows)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable

from app_meta import APP_VERSION, GITHUB_REPO

_SEMVER_RE = re.compile(
    r"^\s*[vV]?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?\s*$"
)
_SHA256_LINE_RE = re.compile(r"([0-9a-fA-F]{64})\s+\*?([^\s\r\n]+)")
_SHA256_COLON_RE = re.compile(r"([^\s:]+)\s*:\s*([0-9a-fA-F]{64})")
_SHA256_BARE_RE = re.compile(r"^\s*([0-9a-fA-F]{64})\s*$")


def normalize_version_str(ver: str) -> str:
    m = _SEMVER_RE.match(str(ver or ""))
    if not m:
        return str(ver or "").strip().lstrip("vV")
    maj = int(m.group(1) or 0)
    min_v = int(m.group(2) or 0)
    pat = int(m.group(3) or 0)
    pre = f"-{m.group(4)}" if m.group(4) else ""
    return f"{maj}.{min_v}.{pat}{pre}"


def parse_semver(ver: str) -> tuple[int, int, int, int, tuple[tuple[int, int, str], ...]] | None:
    """Разбирает тег вида v2.1.0 / 2.2.0-rc.1 в сравнимый кортеж."""
    m = _SEMVER_RE.match(str(ver or ""))
    if not m:
        return None
    maj = int(m.group(1) or 0)
    min_v = int(m.group(2) or 0)
    pat = int(m.group(3) or 0)
    pre_raw = m.group(4) or ""
    if not pre_raw:
        return (maj, min_v, pat, 1, ())
    pre_parts: list[tuple[int, int, str]] = []
    for tok in pre_raw.split("."):
        if tok.isdigit():
            pre_parts.append((0, int(tok), ""))
        else:
            pre_parts.append((1, 0, tok.lower()))
    return (maj, min_v, pat, 0, tuple(pre_parts))


def is_newer_version(remote_ver: str, current_ver: str = APP_VERSION) -> bool:
    """Возвращает True, если remote_ver строго новее current_ver по SemVer."""
    r = parse_semver(remote_ver)
    c = parse_semver(current_ver)
    if r is None or c is None:
        return False
    return r > c


def parse_sha256_manifest(text: str, asset_name: str) -> str | None:
    """Извлекает ожидаемый SHA-256 для asset_name из sha256sums.txt или .sha256 файла."""
    raw = str(text or "")
    target = Path(asset_name or "").name.lower()
    if not raw.strip() or not target:
        return None

    for line in raw.splitlines():
        m = _SHA256_LINE_RE.search(line.strip())
        if m and Path(m.group(2)).name.lower() == target:
            return m.group(1).lower()
        mc = _SHA256_COLON_RE.search(line.strip())
        if mc and Path(mc.group(1)).name.lower() == target:
            return mc.group(2).lower()

    non_empty = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if len(non_empty) == 1:
        mb = _SHA256_BARE_RE.match(non_empty[0])
        if mb:
            return mb.group(1).lower()
    return None


def verify_file_sha256(file_path: Path, expected_hex: str) -> bool:
    clean = str(expected_hex or "").strip().lower().removeprefix("sha256:")
    if not re.fullmatch(r"[0-9a-f]{64}", clean):
        return False
    h = hashlib.sha256()
    with open(file_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().lower() == clean


def _find_checksum_asset(assets: list[dict[str, Any]], target_name: str) -> dict[str, Any] | None:
    t_low = target_name.lower()
    exact = None
    manifest = None
    for a in assets:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name") or "")
        nl = name.lower()
        url = str(a.get("browser_download_url") or "")
        if not url:
            continue
        if nl in (f"{t_low}.sha256", f"{t_low}.sha256.txt"):
            exact = a
            break
        if any(tok in nl for tok in ("sha256sums", "checksums", "sha256.txt")):
            manifest = a
    return exact or manifest


def select_windows_asset(assets: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """Выбирает подходящий ассет релиза Windows по приоритету (.zip portable > .exe)."""
    if not assets or not isinstance(assets, list):
        return None

    ranked: list[tuple[int, int, dict[str, Any]]] = []
    for idx, raw in enumerate(assets):
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()
        url = str(raw.get("browser_download_url") or "").strip()
        if not name or not url:
            continue
        nl = name.lower()
        if nl.endswith((".blockmap", ".sig", ".asc", ".sha256", ".txt", ".md", ".tar.gz", ".dmg", ".appimage", ".deb")):
            continue
        if "linux" in nl or "macos" in nl or "darwin" in nl:
            continue

        prio: int | None = None
        if nl.endswith(".zip"):
            if re.search(r"(fb2|repair|studio).*(win|x64|64|portable)", nl) or nl.startswith("fb2repairstudio"):
                prio = 0
            elif "win" in nl or "studio" in nl or "portable" in nl:
                prio = 2
            else:
                prio = 4
        elif nl.endswith(".exe"):
            if "fb2" in nl or "studio" in nl or "repair" in nl:
                prio = 1
            else:
                prio = 3
        if prio is not None:
            ranked.append((prio, idx, raw))

    if not ranked:
        return None

    ranked.sort(key=lambda x: (x[0], x[1]))
    chosen = dict(ranked[0][2])
    cname = str(chosen.get("name") or "")

    digest = str(chosen.get("digest") or "").strip()
    if digest.lower().startswith("sha256:"):
        chosen["sha256_expected"] = digest.split(":", 1)[1].strip().lower()

    chk_asset = _find_checksum_asset(assets, cname)
    if chk_asset is not None:
        chosen["sha256_url"] = str(chk_asset.get("browser_download_url") or "")
        chosen["sha256_name"] = str(chk_asset.get("name") or "")
    return chosen


def _http_get_text(url: str, *, timeout: float = 8.0, accept: str = "application/vnd.github+json") -> tuple[int, str]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"FB2RepairStudio/{APP_VERSION}",
            "Accept": accept,
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        status = int(getattr(resp, "status", 200) or 200)
        body = resp.read().decode("utf-8", errors="replace")
        return status, body


def check_for_update(
    *,
    current_version: str = APP_VERSION,
    repo: str = GITHUB_REPO,
    timeout: float = 8.0,
    api_url: str | None = None,
) -> dict[str, Any]:
    """Неблокирующая проверка последнего релиза на GitHub Releases API."""
    clean_repo = str(repo or GITHUB_REPO).strip().strip("/")
    url = api_url or f"https://api.github.com/repos/{clean_repo}/releases/latest"
    base_res: dict[str, Any] = {
        "ok": False,
        "update_available": False,
        "current_version": normalize_version_str(current_version),
        "latest_version": "",
        "tag_name": "",
        "release_name": "",
        "release_notes": "",
        "release_url": f"https://github.com/{clean_repo}/releases",
        "published_at": "",
        "asset": None,
        "is_frozen": bool(getattr(sys, "frozen", False)),
        "repo": clean_repo,
        "checked_at": time.time(),
    }

    try:
        _, raw_json = _http_get_text(url, timeout=timeout)
        data = json.loads(raw_json)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            base_res["ok"] = True
            base_res["no_releases"] = True
            base_res["message"] = "Опубликованных релизов пока нет"
            return base_res
        base_res["error"] = f"HTTP {exc.code}: {exc.reason}"
        base_res["message"] = f"Не удалось проверить обновления (HTTP {exc.code})"
        return base_res
    except Exception as exc:
        base_res["error"] = f"{type(exc).__name__}: {exc}"
        base_res["message"] = "Не удалось связаться с GitHub для проверки обновлений"
        return base_res

    if not isinstance(data, dict):
        base_res["error"] = "Некорректный формат ответа GitHub API"
        base_res["message"] = base_res["error"]
        return base_res

    if data.get("draft"):
        base_res["ok"] = True
        base_res["message"] = "Установлена актуальная версия"
        return base_res

    tag = str(data.get("tag_name") or "").strip()
    latest_clean = normalize_version_str(tag or str(data.get("name") or ""))
    asset = select_windows_asset(data.get("assets"))
    newer = is_newer_version(tag or latest_clean, current_version)
    notes = str(data.get("body") or "").strip()
    html_url = str(data.get("html_url") or base_res["release_url"]).strip()

    base_res.update({
        "ok": True,
        "update_available": bool(newer),
        "latest_version": latest_clean,
        "tag_name": tag or f"v{latest_clean}",
        "release_name": str(data.get("name") or tag or latest_clean).strip(),
        "release_notes": notes,
        "release_url": html_url,
        "published_at": str(data.get("published_at") or ""),
        "asset": asset,
        "message": (
            f"Доступна новая версия v{latest_clean}"
            if newer
            else f"Установлена актуальная версия v{base_res['current_version']}"
        ),
    })
    return base_res


def download_update_asset(
    asset: dict[str, Any],
    dest_dir: Path,
    *,
    on_progress: Callable[[int, int, int], None] | None = None,
    stop_event: threading.Event | None = None,
    timeout: float = 45.0,
) -> Path:
    """Потоково скачивает файл обновления во временную папку и проверяет SHA-256 при наличии."""
    if not isinstance(asset, dict):
        raise ValueError("Не указан ассет релиза для загрузки")
    dl_url = str(asset.get("browser_download_url") or "").strip()
    raw_name = Path(str(asset.get("name") or "FB2RepairStudio_update.exe")).name
    if not dl_url:
        raise ValueError("У выбранного релиза отсутствует ссылка для скачивания")

    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / raw_name

    req = urllib.request.Request(
        dl_url,
        headers={"User-Agent": f"FB2RepairStudio/{APP_VERSION}"},
        method="GET",
    )
    hasher = hashlib.sha256()
    downloaded = 0
    total_size = int(asset.get("size") or 0)
    last_emit = 0.0

    with urllib.request.urlopen(req, timeout=timeout) as resp:
        hdr_len = int(resp.headers.get("Content-Length") or 0) if resp.headers else 0
        if hdr_len > 0:
            total_size = hdr_len
        with open(target, "wb") as out_f:
            while True:
                if stop_event is not None and stop_event.is_set():
                    out_f.close()
                    target.unlink(missing_ok=True)
                    raise InterruptedError("Загрузка обновления отменена")
                chunk = resp.read(65536)
                if not chunk:
                    break
                out_f.write(chunk)
                hasher.update(chunk)
                downloaded += len(chunk)
                now = time.monotonic()
                if on_progress is not None and (now - last_emit) >= 0.15:
                    last_emit = now
                    pct = int(round((downloaded / max(total_size, 1)) * 100)) if total_size > 0 else 0
                    on_progress(downloaded, total_size, min(99, pct))

    if on_progress is not None:
        on_progress(downloaded, total_size or downloaded, 100)

    expected_sha = str(asset.get("sha256_expected") or "").strip().lower()
    if not expected_sha and asset.get("sha256_url"):
        try:
            _, chk_txt = _http_get_text(
                str(asset["sha256_url"]),
                timeout=min(float(timeout), 15.0),
                accept="text/plain, application/octet-stream",
            )
            parsed = parse_sha256_manifest(chk_txt, raw_name)
            if parsed:
                expected_sha = parsed
        except Exception:
            expected_sha = ""

    if expected_sha:
        actual_sha = hasher.hexdigest().lower()
        if actual_sha != expected_sha:
            target.unlink(missing_ok=True)
            raise ValueError(
                f"Контрольная сумма SHA-256 не совпадает (ожидалось {expected_sha[:12]}…, получено {actual_sha[:12]}…)"
            )

    return target


def _find_exe_in_extracted_dir(extract_dir: Path, preferred_name: str = "FB2RepairStudio_v2.exe") -> Path | None:
    exes = sorted(extract_dir.rglob("*.exe"))
    if not exes:
        return None
    pref_l = preferred_name.lower()
    for p in exes:
        if p.name.lower() == pref_l:
            return p
    for p in exes:
        if "fb2" in p.name.lower() or "studio" in p.name.lower():
            return p
    return exes[0]


def _is_onedir_exe(exe_path: Path) -> bool:
    return (Path(exe_path).parent / "_internal").is_dir()


def _unique_sibling_dir(path: Path) -> Path:
    candidate = Path(path)
    if not candidate.exists():
        return candidate
    for idx in range(2, 1000):
        candidate = Path(f"{path}-{idx}")
        if not candidate.exists():
            return candidate
    return candidate


def build_windows_updater_script(
    *,
    pid: int,
    current_exe: Path,
    staged_exe: Path,
    stage_dir: Path,
    staged_dir: Path | None = None,
    target_dir: Path | None = None,
    launch_exe: Path | None = None,
    backup_dir: Path | None = None,
) -> str:
    """Генерирует безопасный .bat-скрипт замены после выхода текущего процесса.

    Без ``staged_dir`` сохраняется legacy-поведение onefile (замена только EXE).
    С ``staged_dir`` заменяется вся папка onedir-приложения.
    """
    cur_s = str(current_exe)
    new_s = str(staged_exe)
    stg_s = str(stage_dir)
    if staged_dir is not None and target_dir is not None:
        target_s = str(target_dir)
        staged_s = str(staged_dir)
        launch_s = str(launch_exe or (Path(target_dir) / Path(staged_exe).name))
        lines = [
            "@echo off",
            "chcp 65001 >nul",
            "setlocal enableextensions",
            f'set "TARGET_PID={int(pid)}"',
            f'set "OLD_EXE={cur_s}"',
            f'set "TARGET_DIR={target_s}"',
            f'set "NEW_DIR={staged_s}"',
            f'set "LAUNCH_EXE={launch_s}"',
            f'set "STAGE_DIR={stg_s}"',
        ]
        if backup_dir is not None:
            lines.append(f'set "BACKUP_DIR={backup_dir}"')
        lines.extend([
            "set /a TRIES=0",
            ":wait_pid",
            'tasklist /FI "PID eq %TARGET_PID%" 2>nul | find "%TARGET_PID%" >nul',
            "if errorlevel 1 goto replace_dir",
            "set /a TRIES+=1",
            "if %TRIES% GEQ 60 goto replace_dir",
            "ping 127.0.0.1 -n 2 >nul",
            "goto wait_pid",
            ":replace_dir",
        ])
        if backup_dir is not None:
            lines.extend([
                'if exist "%BACKUP_DIR%" rd /s /q "%BACKUP_DIR%"',
                'move "%TARGET_DIR%" "%BACKUP_DIR%" >nul 2>&1',
                "if errorlevel 1 goto cleanup_only",
                'move "%NEW_DIR%" "%TARGET_DIR%" >nul 2>&1',
                "if errorlevel 1 goto rollback",
            ])
        else:
            lines.extend([
                'if exist "%TARGET_DIR%" goto cleanup_only',
                'move "%NEW_DIR%" "%TARGET_DIR%" >nul 2>&1',
                "if errorlevel 1 goto cleanup_only",
            ])
        lines.extend([
            ":launch_app",
            'start "" "%LAUNCH_EXE%"',
            "goto cleanup_only",
            ":rollback",
            'move "%BACKUP_DIR%" "%TARGET_DIR%" >nul 2>&1',
            "if errorlevel 1 goto cleanup_only",
            'start "" "%OLD_EXE%"',
            ":cleanup_only",
        ])
        if backup_dir is not None:
            lines.append(
                'start "" /b cmd /c "ping 127.0.0.1 -n 3 >nul & if exist "%BACKUP_DIR%" rd /s /q "%BACKUP_DIR%" & rd /s /q "%STAGE_DIR%"'
            )
        else:
            lines.append(
                'start "" /b cmd /c "ping 127.0.0.1 -n 3 >nul & rd /s /q "%STAGE_DIR%"'
            )
        lines.extend(["endlocal", ""])
        return "\r\n".join(lines)
    return "\r\n".join([
        "@echo off",
        "chcp 65001 >nul",
        "setlocal enableextensions",
        f'set "TARGET_PID={int(pid)}"',
        f'set "TARGET_EXE={cur_s}"',
        f'set "NEW_EXE={new_s}"',
        f'set "STAGE_DIR={stg_s}"',
        "set /a TRIES=0",
        ":wait_pid",
        'tasklist /FI "PID eq %TARGET_PID%" 2>nul | find "%TARGET_PID%" >nul',
        "if errorlevel 1 goto copy_exe",
        "set /a TRIES+=1",
        "if %TRIES% GEQ 60 goto copy_exe",
        "ping 127.0.0.1 -n 2 >nul",
        "goto wait_pid",
        ":copy_exe",
        "set /a CTRY=0",
        ":copy_retry",
        'copy /Y "%NEW_EXE%" "%TARGET_EXE%" >nul 2>&1',
        "if not errorlevel 1 goto launch_app",
        "set /a CTRY+=1",
        "if %CTRY% GEQ 5 goto cleanup_only",
        "ping 127.0.0.1 -n 2 >nul",
        "goto copy_retry",
        ":launch_app",
        'start "" "%TARGET_EXE%"',
        ":cleanup_only",
        'start "" /b cmd /c "ping 127.0.0.1 -n 3 >nul & rd /s /q "%STAGE_DIR%""',
        "endlocal",
        "",
    ])


def apply_windows_update(
    downloaded_path: Path,
    *,
    current_exe: Path | None = None,
    pid: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Подготавливает замену exe во внешнем detached-скрипте (не перезаписывает данные пользователя)."""
    is_frozen = bool(getattr(sys, "frozen", False))
    if not is_frozen and not dry_run:
        return {
            "ok": False,
            "dev_mode": True,
            "message": "В режиме запуска из исходников автообновление отключено — откройте страницу релиза на GitHub.",
        }

    src = Path(downloaded_path)
    if not src.is_file():
        return {"ok": False, "message": "Скачанный файл обновления не найден"}

    target_exe = Path(current_exe) if current_exe is not None else Path(sys.executable).resolve()
    target_pid = int(pid) if pid is not None else os.getpid()
    stage_dir = src.parent

    if src.suffix.lower() == ".zip":
        unpack_dir = stage_dir / "unpacked"
        unpack_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(src, "r") as zf:
            for member in zf.infolist():
                rel = Path(member.filename)
                if rel.is_absolute() or ".." in rel.parts:
                    continue
                zf.extract(member, unpack_dir)
        found_exe = _find_exe_in_extracted_dir(unpack_dir, target_exe.name)
        if found_exe is None:
            return {"ok": False, "message": "Внутри ZIP-архива не найден исполняемый файл (.exe)"}
        staged_exe = found_exe
    elif src.suffix.lower() == ".exe":
        staged_exe = src
    else:
        return {"ok": False, "message": f"Неподдерживаемый формат файла обновления: {src.suffix}"}

    staged_app_dir = staged_exe.parent
    target_app_dir = target_exe.parent
    staged_is_onedir = _is_onedir_exe(staged_exe)
    target_is_onedir = _is_onedir_exe(target_exe)
    update_mode = "onefile"
    destination_dir: Path | None = None
    backup_dir: Path | None = None
    staged_dir_for_script: Path | None = None
    launch_exe = target_exe
    if staged_is_onedir:
        update_mode = "onedir"
        staged_dir_for_script = staged_app_dir
        if target_is_onedir:
            destination_dir = target_app_dir
            backup_dir = _unique_sibling_dir(target_app_dir.with_name(target_app_dir.name + ".backup-old"))
        else:
            destination_dir = _unique_sibling_dir(target_exe.with_name(target_exe.stem + "_app"))
        launch_exe = destination_dir / staged_exe.name
    elif target_is_onedir:
        return {
            "ok": False,
            "message": "Пакет обновления не содержит папку _internal и не подходит для onedir-версии. Скачайте полный архив релиза вручную.",
        }

    bat_content = build_windows_updater_script(
        pid=target_pid,
        current_exe=target_exe,
        staged_exe=staged_exe,
        stage_dir=stage_dir,
        staged_dir=staged_dir_for_script,
        target_dir=destination_dir,
        launch_exe=launch_exe,
        backup_dir=backup_dir,
    )
    bat_path = stage_dir / "apply_update.bat"
    bat_path.write_text(bat_content, encoding="utf-8")

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "mode": update_mode,
            "script_path": str(bat_path),
            "script_text": bat_content,
            "staged_exe": str(staged_exe),
            "staged_dir": str(staged_dir_for_script) if staged_dir_for_script else None,
            "target_exe": str(target_exe),
            "target_dir": str(destination_dir) if destination_dir else None,
            "launch_exe": str(launch_exe),
            "backup_dir": str(backup_dir) if backup_dir else None,
        }

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    subprocess.Popen(
        ["cmd.exe", "/c", str(bat_path)],
        cwd=str(stage_dir),
        creationflags=flags,
        close_fds=True,
    )
    return {
        "ok": True,
        "restarting": True,
        "mode": update_mode,
        "script_path": str(bat_path),
        "target_exe": str(target_exe),
        "target_dir": str(destination_dir) if destination_dir else None,
        "launch_exe": str(launch_exe),
    }


def make_temp_update_dir() -> Path:
    return Path(tempfile.mkdtemp(prefix="fb2repair_ota_"))
