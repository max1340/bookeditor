# -*- coding: utf-8 -*-
"""OTA-обновления через GitHub Releases для FB2 Repair Studio v2 (Windows)."""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import os
import re
import shutil
import stat
import struct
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

from app.core import diagnostics as diag
from app.core import messages as msg_catalog
from app.core.config import APP_VERSION, GITHUB_REPO
from app.core.i18n import normalize_lang, tr

_log = logging.getLogger(diag.LOGGER_NAME)


class UpdateVerificationError(ValueError):
    """Ошибка проверки пакета обновления (размер, SHA-256, PE, ZIP).

    Наследует ValueError, чтобы прежние ``except ValueError`` продолжали работать.
    ``code`` — ключ каталога ``app.core.messages``; ``detail`` — техническая
    причина (уходит в журнал OTA и поле ``detail``, не в текст для пользователя).
    """

    def __init__(self, code: str, detail: str, *, failed_step: str = "verify") -> None:
        super().__init__(detail)
        self.code = str(code)
        self.detail = str(detail)
        self.failed_step = str(failed_step)


def update_failure(code: str, *, detail: str = "", failed_step: str = "", lang: str = "ru", **extra: Any) -> dict[str, Any]:
    """Результат-ошибка OTA: человеческий текст из каталога + техническая деталь отдельно."""
    described = msg_catalog.describe(code, lang=lang)
    out: dict[str, Any] = {
        "ok": False,
        "code": described["code"],
        "message": described["message"],
        "hint": described["hint"],
        "failed_step": str(failed_step or ""),
    }
    if detail:
        out["detail"] = diag.mask_secrets(str(detail))
    out.update(extra)
    return out


def _verification_failure(exc: BaseException, *, lang: str = "ru") -> dict[str, Any]:
    """Превращает исключение проверки пакета в результат OTA (код, шаг, деталь для журнала)."""
    code = str(getattr(exc, "code", "") or "update_package_corrupt")
    step = str(getattr(exc, "failed_step", "") or "verify")
    detail = str(getattr(exc, "detail", "") or exc)
    _log.warning("OTA: пакет обновления не прошёл проверку (%s): %s", code, diag.mask_secrets(detail))
    return update_failure(code, detail=detail, failed_step=step, lang=lang)

_SEMVER_RE = re.compile(
    r"^\s*[vV]?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?\s*$"
)
_SHA256_LINE_RE = re.compile(r"([0-9a-fA-F]{64})\s+\*?([^\s\r\n]+)")
_SHA256_COLON_RE = re.compile(r"([^\s:]+)\s*:\s*([0-9a-fA-F]{64})")
_SHA256_BARE_RE = re.compile(r"^\s*([0-9a-fA-F]{64})\s*$")
_SETUP_ASSET_RE = re.compile(
    r"^FB2-Repair-Studio-Setup-v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?-win64\.exe$",
    re.IGNORECASE,
)
_PORTABLE_ASSET_RE = re.compile(
    r"^FB2-Repair-Studio-v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?-win64\.zip$",
    re.IGNORECASE,
)
UPDATE_TEMP_DIR_NAME = "fb2_repair_update"
DOWNLOAD_CHUNK_SIZE = 65536
HASH_CHUNK_SIZE = 131072
CHECKSUM_FETCH_TIMEOUT_SEC = 3.0
DOWNLOAD_MAX_ATTEMPTS = 3
DOWNLOAD_RETRY_BACKOFF_SEC = 2.0


def detect_install_mode(executable: Path | None = None) -> str:
    """Возвращает ``installed`` для копии Inno Setup и ``portable`` для ZIP/onefile."""
    exe = Path(executable) if executable is not None else Path(sys.executable)
    return "installed" if (exe.resolve().parent / "unins000.exe").is_file() else "portable"


def get_update_temp_root() -> Path:
    return Path(tempfile.gettempdir()) / UPDATE_TEMP_DIR_NAME


def cleanup_update_temp_dir() -> None:
    """Удаляет остатки прошлых OTA-загрузок; занятый активный Setup.exe не трогает."""
    root = get_update_temp_root()
    if not root.is_dir():
        return
    for child in root.iterdir():
        try:
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()
        except OSError:
            # При автозапуске новой версии старый установщик ещё может завершаться.
            pass
    try:
        root.rmdir()
    except OSError:
        pass


def make_temp_update_dir(key: str = "") -> Path:
    """Каталог загрузки. С ``key`` (тег релиза) он стабилен — недокачанный .part переживает повтор."""
    root = get_update_temp_root()
    root.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^0-9A-Za-z._-]+", "_", str(key or "")).strip("._")
    if safe:
        stable = root / f"resume-{safe}"
        stable.mkdir(parents=True, exist_ok=True)
        return stable
    return Path(tempfile.mkdtemp(prefix="download-", dir=root))


def _hash_file_into(hasher: Any, path: Path, limit: int) -> None:
    """Добавляет в хеш первые ``limit`` байт файла (для докачки .part)."""
    left = int(limit)
    with open(path, "rb") as fh:
        while left > 0:
            block = fh.read(min(HASH_CHUNK_SIZE, left))
            if not block:
                break
            hasher.update(block)
            left -= len(block)


def _is_retryable_download_error(exc: BaseException) -> bool:
    """Сетевые сбои и 5xx/429 стоит повторить; 4xx, отмена и ошибки проверки — нет."""
    if isinstance(exc, (InterruptedError, ValueError)):
        return False
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in (408, 425, 429) or exc.code >= 500
    return isinstance(exc, (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError))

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
        for chunk in iter(lambda: fh.read(HASH_CHUNK_SIZE), b""):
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
        if any(tok in nl for tok in ("sha256sums", "checksums", "sha256.txt")):
            manifest = a
    # Общий sha256sums.txt — обязательный релизный манифест для обоих артефактов.
    return manifest or exact


def select_windows_asset(
    assets: list[dict[str, Any]] | None,
    mode: str = "portable",
) -> dict[str, Any] | None:
    """Выбирает строго Setup.exe для installed либо portable ZIP для portable."""
    if not assets or not isinstance(assets, list):
        return None
    clean_mode = str(mode or "portable").strip().lower()
    if clean_mode not in ("installed", "portable"):
        raise ValueError(f"Неизвестный режим установки: {mode}")
    name_re = _SETUP_ASSET_RE if clean_mode == "installed" else _PORTABLE_ASSET_RE

    for raw in assets:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()
        url = str(raw.get("browser_download_url") or "").strip()
        if not url or not name_re.fullmatch(name):
            continue

        chosen = dict(raw)
        digest = str(chosen.get("digest") or "").strip()
        if digest.lower().startswith("sha256:"):
            chosen["sha256_expected"] = digest.split(":", 1)[1].strip().lower()
        chk_asset = _find_checksum_asset(assets, name)
        if chk_asset is not None:
            chosen["sha256_url"] = str(chk_asset.get("browser_download_url") or "")
            chosen["sha256_name"] = str(chk_asset.get("name") or "")
        return chosen

    # Совместимость со старыми ZIP-релизами до введения единой схемы имён.
    if clean_mode == "portable":
        for raw in assets:
            if not isinstance(raw, dict):
                continue
            name = str(raw.get("name") or "").strip()
            url = str(raw.get("browser_download_url") or "").strip()
            nl = name.lower()
            if not url or not nl.endswith(".zip") or any(os_name in nl for os_name in ("linux", "macos", "darwin")):
                continue
            if not ("fb2" in nl or "repair" in nl or "studio" in nl):
                continue
            chosen = dict(raw)
            digest = str(chosen.get("digest") or "").strip()
            if digest.lower().startswith("sha256:"):
                chosen["sha256_expected"] = digest.split(":", 1)[1].strip().lower()
            chk_asset = _find_checksum_asset(assets, name)
            if chk_asset is not None:
                chosen["sha256_url"] = str(chk_asset.get("browser_download_url") or "")
                chosen["sha256_name"] = str(chk_asset.get("name") or "")
            return chosen
    return None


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
    install_mode: str | None = None,
    executable: Path | None = None,
    lang: str = "ru",
) -> dict[str, Any]:
    """Проверяет GitHub Releases и выбирает пакет для текущего способа установки."""
    clean_repo = str(repo or GITHUB_REPO).strip().strip("/")
    mode = str(install_mode or detect_install_mode(executable)).strip().lower()
    if mode not in ("installed", "portable"):
        raise ValueError(f"Неизвестный режим установки: {mode}")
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
        "install_mode": mode,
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
            base_res["message"] = tr("updater.no_releases", lang)
            return base_res
        base_res.update(update_failure(
            "update_check_failed",
            detail=f"HTTP {exc.code}: {exc.reason}",
            failed_step="",
            lang=lang,
        ))
        base_res["error"] = base_res["message"]
        return base_res
    except Exception as exc:
        base_res.update(update_failure(
            "update_check_failed",
            detail=f"{type(exc).__name__}: {exc}",
            failed_step="",
            lang=lang,
        ))
        base_res["error"] = base_res["message"]
        return base_res

    if not isinstance(data, dict):
        base_res.update(update_failure(
            "update_check_failed",
            detail="Некорректный формат ответа GitHub API",
            failed_step="",
            lang=lang,
        ))
        base_res["error"] = base_res["message"]
        return base_res

    if data.get("draft"):
        base_res["ok"] = True
        base_res["message"] = tr("updater.up_to_date", lang)
        return base_res

    tag = str(data.get("tag_name") or "").strip()
    latest_clean = normalize_version_str(tag or str(data.get("name") or ""))
    asset = select_windows_asset(data.get("assets"), mode=mode)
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
            tr("updater.new_available", lang, version=latest_clean)
            if newer
            else tr("updater.up_to_date_ver", lang, version=base_res["current_version"])
        ),
    })
    return base_res


def _fetch_checksum_manifest(sha_url: str, raw_name: str, timeout: float) -> str:
    """Загружает манифест контрольных сумм с жёстким общим дедлайном.

    ``urllib`` timeout не ограничивает DNS и цепочку редиректов GitHub asset →
    objects.githubusercontent.com, поэтому запрос выполняется в daemon-потоке,
    а ожидание ограничено ``join(deadline)``. Если поток не завершился — возвращаем
    пустую строку, чтобы вызывающий код мог использовать digest GitHub API.
    """
    deadline = max(0.1, min(float(timeout), CHECKSUM_FETCH_TIMEOUT_SEC))
    result: dict[str, str] = {"text": ""}

    def _worker() -> None:
        try:
            _, body = _http_get_text(
                sha_url,
                timeout=deadline,
                accept="text/plain, application/octet-stream",
            )
            result["text"] = str(body or "")
        except Exception as exc:
            _log.warning(
                "OTA: не удалось загрузить манифест контрольных сумм %s: %s",
                sha_url,
                exc,
            )

    worker = threading.Thread(target=_worker, daemon=True)
    worker.start()
    worker.join(deadline)
    if worker.is_alive():
        _log.warning(
            "OTA: таймаут загрузки манифеста контрольных сумм (%.1f с): %s",
            deadline,
            sha_url,
        )
        return ""
    return result["text"]


def _resolve_expected_sha256(asset: dict[str, Any], raw_name: str, timeout: float) -> str:
    """Возвращает ожидаемый SHA-256 ассета.

    Если ``sha256_expected`` (digest GitHub API) валиден — используем его сразу
    без сетевого запроса. Если ``sha256_url`` нет — сетевых запросов не делаем.
    Иначе один запрос манифеста с жёстким дедлайном не более
    ``CHECKSUM_FETCH_TIMEOUT_SEC`` (без ретраев); при ошибке/пустом результате
    возвращается ``fallback``.
    """
    expected_sha = str(asset.get("sha256_expected") or "").strip().lower().removeprefix("sha256:")
    fallback = expected_sha if re.fullmatch(r"[0-9a-f]{64}", expected_sha) else ""

    if fallback:
        _log.info("OTA: используется SHA-256 из digest GitHub API для %s", raw_name)
        return fallback

    sha_url = str(asset.get("sha256_url") or "").strip()
    if not sha_url:
        return fallback

    chk_txt = _fetch_checksum_manifest(sha_url, raw_name, timeout)
    parsed = parse_sha256_manifest(chk_txt, raw_name)
    if parsed:
        return parsed
    return fallback


def download_update_asset(
    asset: dict[str, Any],
    dest_dir: Path,
    *,
    on_progress: Callable[[int, int, int], None] | None = None,
    on_phase: Callable[[str], None] | None = None,
    stop_event: threading.Event | None = None,
    timeout: float = 45.0,
    on_verified: Callable[[str], None] | None = None,
    max_attempts: int = DOWNLOAD_MAX_ATTEMPTS,
    backoff_sec: float = DOWNLOAD_RETRY_BACKOFF_SEC,
) -> Path:
    """Скачивает обновление в ``.part``, обязательно проверяет размер и SHA-256, затем атомарно переименовывает.

    Без достоверной контрольной суммы обновление не считается готовым и выбрасывает ValueError.
    """
    if not isinstance(asset, dict):
        raise UpdateVerificationError("update_no_asset", "Не указан ассет релиза для загрузки", failed_step="download")
    dl_url = str(asset.get("browser_download_url") or "").strip()
    raw_name = Path(str(asset.get("name") or "FB2RepairStudio_update.exe")).name
    if not dl_url:
        raise UpdateVerificationError(
            "update_no_asset", "У выбранного релиза отсутствует ссылка для скачивания", failed_step="download",
        )

    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / raw_name
    part_path = dest_dir / (raw_name + ".part")
    target.unlink(missing_ok=True)

    expected_size = int(asset.get("size") or 0)
    download_started = time.monotonic()
    last_emit = [0.0]

    def _stop_check() -> None:
        if stop_event is not None and stop_event.is_set():
            raise InterruptedError("Загрузка обновления отменена")

    def _attempt() -> tuple[int, int, "hashlib._Hash", int]:
        """Одна попытка скачивания; при наличии .part докачивает его через HTTP Range."""
        exp = expected_size
        offset = part_path.stat().st_size if part_path.is_file() else 0
        if offset and exp > 0 and offset >= exp:
            part_path.unlink(missing_ok=True)
            offset = 0
        headers = {"User-Agent": f"FB2RepairStudio/{APP_VERSION}"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        req = urllib.request.Request(dl_url, headers=headers, method="GET")
        hasher = hashlib.sha256()
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if offset and getattr(resp, "status", 200) != 206:
                # Сервер проигнорировал Range — качаем с нуля.
                offset = 0
            hdr_len = int(resp.headers.get("Content-Length") or 0) if resp.headers else 0
            total = exp
            if hdr_len > 0 and exp <= 0:
                total = offset + hdr_len
                exp = total
            if offset:
                _hash_file_into(hasher, part_path, offset)
            downloaded = offset
            with open(part_path, "ab" if offset else "wb") as out_f:
                while True:
                    _stop_check()
                    chunk = resp.read(DOWNLOAD_CHUNK_SIZE)
                    if not chunk:
                        break
                    if exp > 0 and downloaded + len(chunk) > exp:
                        raise UpdateVerificationError("update_package_corrupt", "Превышен размер пакета")
                    out_f.write(chunk)
                    hasher.update(chunk)
                    downloaded += len(chunk)
                    now = time.monotonic()
                    if on_progress is not None and (now - last_emit[0]) >= 0.15:
                        last_emit[0] = now
                        pct = int(round((downloaded / max(total, 1)) * 100)) if total > 0 else 0
                        on_progress(downloaded, total, min(99, pct))
                out_f.flush()
                os.fsync(out_f.fileno())
        return downloaded, total, hasher, exp

    attempt = 0
    while True:
        attempt += 1
        try:
            downloaded, total_size, hasher, expected_size = _attempt()
            break
        except InterruptedError:
            part_path.unlink(missing_ok=True)
            target.unlink(missing_ok=True)
            raise
        except BaseException as exc:
            if isinstance(exc, urllib.error.HTTPError) and exc.code == 416:
                # Диапазон не принят: .part устарел, следующая попытка начнёт с нуля.
                part_path.unlink(missing_ok=True)
                if attempt < max_attempts:
                    continue
            if _is_retryable_download_error(exc):
                _log.warning("OTA: сбой загрузки (попытка %d/%d): %s", attempt, max_attempts, exc)
                if attempt < max_attempts:
                    if on_phase is not None:
                        on_phase(f"retrying:{attempt + 1}:{max_attempts}")
                    delay = backoff_sec * attempt
                    if stop_event is not None:
                        stop_event.wait(delay)
                    else:
                        time.sleep(delay)
                    if stop_event is not None and stop_event.is_set():
                        part_path.unlink(missing_ok=True)
                        raise InterruptedError("Загрузка обновления отменена") from exc
                    continue
                # Попытки кончились: .part оставляем — ручное «Повторить» докачает файл.
                target.unlink(missing_ok=True)
                raise
            part_path.unlink(missing_ok=True)
            target.unlink(missing_ok=True)
            raise

    _log.info(
        "OTA: загрузка %s завершена за %.2f с, байт: %d",
        raw_name,
        time.monotonic() - download_started,
        downloaded,
    )

    try:
        if stop_event is not None and stop_event.is_set():
            raise InterruptedError("Проверка обновления отменена")
        if on_phase is not None:
            on_phase("preparing")
        _log.info("OTA: начало проверки (preparing) для %s", raw_name)
        if stop_event is not None and stop_event.is_set():
            raise InterruptedError("Проверка обновления отменена")
        if expected_size > 0 and downloaded != expected_size:
            raise UpdateVerificationError(
                "update_package_corrupt",
                f"Размер скачанного файла не совпадает с релизом (ожидалось {expected_size}, получено {downloaded})",
            )

        resolve_started = time.monotonic()
        expected_sha = _resolve_expected_sha256(asset, raw_name, timeout)
        _log.info(
            "OTA: _resolve_expected_sha256 занял %.2f с, expected_sha=%s",
            time.monotonic() - resolve_started,
            "да" if expected_sha else "нет",
        )
        if stop_event is not None and stop_event.is_set():
            raise InterruptedError("Проверка обновления отменена")
        actual_sha = hasher.hexdigest().lower()
        if expected_sha:
            if actual_sha != expected_sha:
                raise UpdateVerificationError(
                    "update_checksum_mismatch",
                    f"Контрольная сумма SHA-256 не совпадает (ожидалось {expected_sha[:12]}…, получено {actual_sha[:12]}…)",
                )
            _log.info("OTA: SHA-256 совпадает (%s…)", actual_sha[:12])
        else:
            raise UpdateVerificationError("update_checksum_missing", "Нет SHA-256 для " + raw_name)
        if on_verified is not None:
            on_verified(actual_sha)
        if stop_event is not None and stop_event.is_set():
            raise InterruptedError("Проверка обновления отменена")
    except BaseException:
        part_path.unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        raise

    os.replace(part_path, target)
    _log.info("OTA: файл переименован в %s", target)
    if on_progress is not None:
        on_progress(downloaded, total_size or downloaded, 100)
    _log.info("OTA: финальный on_progress(100) отправлен")
    return target


_MAX_UNPACKED_BYTES = 2 * 1024 * 1024 * 1024
_IGNORED_EXE_NAMES = {"uninstall.exe", "unins000.exe", "setup.exe", "otar.exe"}


_PE_MACHINE_AMD64 = 0x8664
_PE_MACHINE_I386 = 0x014C


def validate_windows_pe(path: Path) -> None:
    """Проверяет, что файл — корректный исполняемый файл Windows (PE32/PE32+).

    Читает DOS-заголовок (``MZ`` и ``e_lfanew``), сигнатуру ``PE\\0\\0`` и
    поле Machine. Допускаются x86 (0x014C, PE32) и AMD64 (0x8664, PE32+).
    При любой невалидности выбрасывает ValueError.
    """
    file_path = Path(path)
    corrupt = "update_package_corrupt"
    try:
        if file_path.stat().st_size == 0:
            raise UpdateVerificationError(corrupt, f"Файл {file_path.name} пуст")
        with open(file_path, "rb") as fh:
            dos_header = fh.read(0x40)
            if len(dos_header) < 0x40:
                raise UpdateVerificationError(corrupt, f"Файл {file_path.name} слишком короткий для PE-заголовка")
            if dos_header[:2] != b"MZ":
                raise UpdateVerificationError(
                    corrupt, f"Файл {file_path.name} не является исполняемым файлом Windows (нет сигнатуры MZ)",
                )
            e_lfanew = struct.unpack_from("<I", dos_header, 0x3C)[0]
            if e_lfanew < 0x40:
                raise UpdateVerificationError(
                    corrupt, f"Файл {file_path.name} содержит некорректное смещение PE-заголовка: {e_lfanew}",
                )
            fh.seek(e_lfanew)
            pe_header = fh.read(6)
    except OSError as exc:
        raise UpdateVerificationError(corrupt, f"Не удалось прочитать файл {file_path.name}: {exc}") from exc

    if len(pe_header) < 6 or pe_header[:4] != b"PE\0\0":
        raise UpdateVerificationError(corrupt, f"Файл {file_path.name} не содержит корректной сигнатуры PE-заголовка")
    machine = struct.unpack_from("<H", pe_header, 4)[0]
    if machine not in (_PE_MACHINE_I386, _PE_MACHINE_AMD64):
        raise UpdateVerificationError(
            corrupt, f"Файл {file_path.name} имеет неподдерживаемую архитектуру PE: 0x{machine:04x}",
        )


# Обратная совместимость: прежнее имя проверки PE-файла.
validate_windows_pe64 = validate_windows_pe


def _find_exe_in_extracted_dir(extract_dir: Path, preferred_name: str = "FB2RepairStudio_v2.exe") -> Path | None:
    """Ищет главный EXE приложения: не в _internal, мельче по вложенности, с именем приложения."""
    extract_dir = Path(extract_dir)
    candidates: list[Path] = []
    for p in extract_dir.rglob("*.exe"):
        if not p.is_file():
            continue
        try:
            rel = p.relative_to(extract_dir)
        except ValueError:
            continue
        if "_internal" in rel.parts:
            continue
        if p.name.lower() in _IGNORED_EXE_NAMES:
            continue
        candidates.append(p)
    if not candidates:
        return None

    def score(p: Path) -> tuple[int, int, int, str]:
        rel = p.relative_to(extract_dir)
        depth = len(rel.parts) - 1
        nl = p.name.lower()
        if nl == str(preferred_name or "").lower():
            name_rank = 0
        elif "fb2" in nl or "studio" in nl:
            name_rank = 1
        else:
            name_rank = 2
        return (depth, name_rank, len(p.name), str(p).lower())

    candidates.sort(key=score)
    return candidates[0]


def _extract_update_zip(src: Path, unpack_dir: Path) -> None:
    """Проверяет ZIP (CRC, защита от zip-slip/симлинков/zip-bomb) и распаковывает его."""
    unpack_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(src, "r") as zf:
        total_size = 0
        for member in zf.infolist():
            raw_name = str(member.filename or "")
            normalized = raw_name.replace("\\", "/")
            parts = [part for part in normalized.split("/") if part not in ("", ".")]
            if (
                normalized.startswith("/")
                or re.match(r"^[A-Za-z]:", normalized)
                or ".." in parts
                or not parts
                or ":" in normalized
            ):
                raise UpdateVerificationError(
                    "update_package_corrupt", f"ZIP-архив содержит недопустимый путь: {raw_name}",
                )
            if stat.S_ISLNK((int(member.external_attr) >> 16) & 0xFFFF):
                raise UpdateVerificationError(
                    "update_package_corrupt", f"ZIP-архив содержит символическую ссылку: {raw_name}",
                )
            total_size += int(member.file_size or 0)
            if total_size > _MAX_UNPACKED_BYTES:
                raise UpdateVerificationError(
                    "update_package_corrupt", "ZIP-архив обновления слишком большой после распаковки",
                )
        # ZipExtFile проверяет CRC при чтении до конца. До этого проверяем весь каталог.
        for member in zf.infolist():
            zf.extract(member, unpack_dir)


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


def _ps_literal(value: str | Path) -> str:
    """PowerShell-строка в одинарных кавычках с удвоением внутренних кавычек."""
    return "'" + str(value).replace("'", "''") + "'"


def build_windows_installer_script(
    *,
    pid: int,
    current_exe: Path,
    staged_exe: Path,
    stage_dir: Path,
    mode: str,
    target_dir: Path | None = None,
    staged_dir: Path | None = None,
    backup_dir: Path | None = None,
    backup_exe: Path | None = None,
    launch_exe: Path | None = None,
) -> str:
    """Генерирует внешний PowerShell-установщик OTA.

    Установщик дожидается именно указанного PID (без таймаута с заменой),
    проверяет новую сборку через ``--self-test``, запускает её и при любой
    ошибке восстанавливает предыдущую версию. ``-NoLaunch`` — для ручных
    тестов установщика без открытия окна приложения.
    """
    launch_s = str(launch_exe or current_exe)
    lines = [
        "param([switch]$NoLaunch)",
        "$ErrorActionPreference = 'Stop'",
        f"$TargetPid = {int(pid)}",
        f"$Mode = {_ps_literal(mode)}",
        f"$OldExe = {_ps_literal(current_exe)}",
        f"$TargetExe = {_ps_literal(current_exe)}",
        f"$StagedExe = {_ps_literal(staged_exe)}",
        f"$StageDir = {_ps_literal(stage_dir)}",
        f"$TargetDir = {_ps_literal(target_dir or '')}",
        f"$NewDir = {_ps_literal(staged_dir or '')}",
        f"$BackupDir = {_ps_literal(backup_dir or '')}",
        f"$BackupExe = {_ps_literal(backup_exe or '')}",
        f"$LaunchExe = {_ps_literal(launch_s)}",
        "$LogPath = Join-Path $StageDir 'ota-install.log'",
        "",
        "function Write-OtaLog([string]$Message) {",
        "  try { Add-Content -LiteralPath $LogPath -Value ('{0} {1}' -f (Get-Date -Format s), $Message) -Encoding UTF8 } catch {}",
        "}",
        "function Invoke-WithRetries([scriptblock]$Action, [string]$What) {",
        "  $try = 0",
        "  while ($true) {",
        "    try { & $Action; return } catch {",
        "      $try += 1",
        "      Write-OtaLog ('Повтор ' + $try + ' после ошибки (' + $What + '): ' + $_.Exception.Message)",
        "      if ($try -ge 10) { throw ('Не удалось выполнить: ' + $What + ' — ' + $_.Exception.Message) }",
        "      Start-Sleep -Seconds 1",
        "    }",
        "  }",
        "}",
        "function Remove-PathRobust([string]$PathToRemove) {",
        "  if (-not $PathToRemove -or -not (Test-Path -LiteralPath $PathToRemove)) { return }",
        "  Invoke-WithRetries { Remove-Item -LiteralPath $PathToRemove -Recurse -Force -ErrorAction Stop } 'удаление' ",
        "}",
        "function Test-AppSelfTest([string]$Exe) {",
        "  if (-not (Test-Path -LiteralPath $Exe)) { Write-OtaLog ('Self-test: нет файла ' + $Exe); return $false }",
        "  $report = Join-Path $StageDir 'ota-self-test.json'",
        "  try {",
        "    $proc = Start-Process -FilePath $Exe -ArgumentList '--self-test', $report -PassThru -WindowStyle Hidden",
        "    if (-not $proc.WaitForExit(120000)) {",
        "      Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue",
        "      Write-OtaLog 'Self-test новой версии не завершился за 120 секунд'",
        "      return $false",
        "    }",
        "    Write-OtaLog ('Self-test новой версии завершился с кодом ' + $proc.ExitCode)",
        "    return ($proc.ExitCode -eq 0)",
        "  } catch {",
        "    Write-OtaLog ('Self-test новой версии не запустился: ' + $_.Exception.Message)",
        "    return $false",
        "  }",
        "}",
        "function Start-AppChecked([string]$Exe) {",
        "  if ($NoLaunch) { Write-OtaLog ('NoLaunch: пропуск запуска ' + $Exe); return }",
        "  if (-not (Test-Path -LiteralPath $Exe)) { throw ('Нет исполняемого файла для запуска: ' + $Exe) }",
        "  $proc = Start-Process -FilePath $Exe -PassThru",
        "  Start-Sleep -Seconds 5",
        "  if ($proc.HasExited) { throw ('Приложение завершилось сразу после запуска с кодом ' + $proc.ExitCode) }",
        "  Write-OtaLog ('Приложение запущено, PID ' + $proc.Id)",
        "}",
        "function Schedule-Cleanup {",
        "  $targets = @()",
        "  if ($BackupDir) { $targets += ('rd /s /q \"' + $BackupDir + '\"') }",
        "  if ($BackupExe) { $targets += ('del /q \"' + $BackupExe + '\"') }",
        "  $targets += ('rd /s /q \"' + $StageDir + '\"')",
        "  $cmdline = 'ping 127.0.0.1 -n 3 >nul & ' + ($targets -join ' & ')",
        "  try { Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', $cmdline -WorkingDirectory $env:TEMP -WindowStyle Hidden } catch {}",
        "}",
        "function Invoke-Rollback {",
        "  Write-OtaLog 'Начинаем откат к предыдущей версии'",
        "  try {",
        "    if ($Mode -eq 'onedir-replace') {",
        "      if ((Test-Path -LiteralPath $TargetDir) -and (Test-Path -LiteralPath $BackupDir)) { Remove-PathRobust $TargetDir }",
        "      if (Test-Path -LiteralPath $BackupDir) {",
        "        Invoke-WithRetries { Move-Item -LiteralPath $BackupDir -Destination $TargetDir -ErrorAction Stop } 'откат папки'",
        "      }",
        "      Start-AppChecked $OldExe",
        "    } elseif ($Mode -eq 'onedir-new') {",
        "      if (Test-Path -LiteralPath $TargetDir) { Remove-PathRobust $TargetDir }",
        "      Start-AppChecked $OldExe",
        "    } elseif ($Mode -eq 'onefile' -and $BackupExe -and (Test-Path -LiteralPath $BackupExe)) {",
        "      Invoke-WithRetries { Copy-Item -LiteralPath $BackupExe -Destination $TargetExe -Force -ErrorAction Stop } 'откат exe'",
        "      Start-AppChecked $OldExe",
        "    } else {",
        "      Start-AppChecked $OldExe",
        "    }",
        "    Write-OtaLog 'Откат выполнен, запущена предыдущая версия'",
        "  } catch {",
        "    Write-OtaLog ('Откат не удался: ' + $_.Exception.Message)",
        "  }",
        "}",
        "",
        "Write-OtaLog ('Старт установщика, режим ' + $Mode + ', ожидаем PID ' + $TargetPid)",
        "$deadline = (Get-Date).AddSeconds(120)",
        "while (Get-Process -Id $TargetPid -ErrorAction SilentlyContinue) {",
        "  if ((Get-Date) -gt $deadline) {",
        "    Write-OtaLog 'Таймаут ожидания закрытия приложения; файлы не заменяем'",
        "    try { Start-AppChecked $OldExe } catch { Write-OtaLog ('Не удалось перезапустить приложение: ' + $_.Exception.Message) }",
        "    exit 2",
        "  }",
        "  Start-Sleep -Milliseconds 500",
        "}",
        "Start-Sleep -Milliseconds 600",
        "",
        "try {",
        "  if ($Mode -eq 'onedir-replace') {",
        "    if (Test-Path -LiteralPath $BackupDir) { throw ('Папка резервной копии уже существует: ' + $BackupDir) }",
        "    Invoke-WithRetries { Move-Item -LiteralPath $TargetDir -Destination $BackupDir -ErrorAction Stop } 'резервная копия папки'",
        "    try {",
        "      Invoke-WithRetries { Move-Item -LiteralPath $NewDir -Destination $TargetDir -ErrorAction Stop } 'замена папки приложения'",
        "    } catch {",
        "      Write-OtaLog ('Не удалось перенести новую папку: ' + $_.Exception.Message)",
        "      Invoke-Rollback",
        "      Schedule-Cleanup",
        "      exit 3",
        "    }",
        "  } elseif ($Mode -eq 'onedir-new') {",
        "    if (Test-Path -LiteralPath $TargetDir) { throw ('Целевая папка уже существует: ' + $TargetDir) }",
        "    Invoke-WithRetries { Move-Item -LiteralPath $NewDir -Destination $TargetDir -ErrorAction Stop } 'установка папки приложения'",
        "  } elseif ($Mode -eq 'onefile') {",
        "    if ($BackupExe) {",
        "      Invoke-WithRetries { Copy-Item -LiteralPath $TargetExe -Destination $BackupExe -Force -ErrorAction Stop } 'резервная копия exe'",
        "    }",
        "    Invoke-WithRetries { Copy-Item -LiteralPath $StagedExe -Destination $TargetExe -Force -ErrorAction Stop } 'замена exe'",
        "  } else {",
        "    throw ('Неизвестный режим обновления: ' + $Mode)",
        "  }",
        "",
        "  $exeToTest = if ($Mode -eq 'onefile') { $TargetExe } else { $LaunchExe }",
        "  if (-not (Test-AppSelfTest $exeToTest)) { throw 'Новая версия не прошла self-test' }",
        "",
        "  try {",
        "    Start-AppChecked $LaunchExe",
        "  } catch {",
        "    Write-OtaLog ('Новая версия не запустилась: ' + $_.Exception.Message)",
        "    Invoke-Rollback",
        "    Schedule-Cleanup",
        "    exit 3",
        "  }",
        "",
        "  Write-OtaLog 'Обновление успешно завершено'",
        "  Schedule-Cleanup",
        "  exit 0",
        "} catch {",
        "  Write-OtaLog ('Ошибка обновления: ' + $_.Exception.Message)",
        "  Invoke-Rollback",
        "  Schedule-Cleanup",
        "  exit 3",
        "}",
        "",
    ]
    return "\r\n".join(lines)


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


def _find_powershell() -> str:
    system_root = os.environ.get("SystemRoot") or r"C:\Windows"
    candidate = Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if candidate.is_file():
        return str(candidate)
    found = shutil.which("powershell.exe") or shutil.which("powershell")
    return found or "powershell.exe"


def build_inno_setup_command(setup_path: Path, *, pid: int | None = None, relaunch: bool = True) -> list[str]:
    """Команда полностью тихого per-user обновления с последующим автозапуском."""
    target_pid = int(pid) if pid is not None else os.getpid()
    if target_pid <= 0:
        raise ValueError("Некорректный PID процесса приложения")
    return [
        str(Path(setup_path).resolve()),
        "/VERYSILENT",
        "/SUPPRESSMSGBOXES",
        "/NORESTART",
        "/SP-",
        "/CLOSEAPPLICATIONS",
        *(["/AUTOSTART=1"] if relaunch else []),
        f"/WAITPID={target_pid}",
    ]


def apply_windows_update(
    downloaded_path: Path,
    *,
    current_exe: Path | None = None,
    pid: int | None = None,
    dry_run: bool = False,
    relaunch: bool = True,
    lang: str = "ru",
) -> dict[str, Any]:
    """Запускает Inno Setup для installed или безопасный ZIP-установщик для portable."""
    clean_lang = normalize_lang(lang)
    is_frozen = bool(getattr(sys, "frozen", False))
    if not is_frozen and not dry_run:
        return {
            "ok": False,
            "dev_mode": True,
            "message": (
                "Auto-update is disabled when running from source — open the GitHub release page."
                if clean_lang == "en"
                else "В режиме запуска из исходников автообновление отключено — откройте страницу релиза на GitHub."
            ),
        }

    src = Path(downloaded_path)
    if not src.is_file():
        return update_failure(
            "update_download_failed", detail=f"Скачанный файл не найден: {src}", failed_step="download", lang=clean_lang,
        )

    target_exe = Path(current_exe) if current_exe is not None else Path(sys.executable).resolve()
    target_pid = int(pid) if pid is not None else os.getpid()
    stage_dir = src.parent
    install_mode = detect_install_mode(target_exe)

    if install_mode == "installed":
        if src.suffix.lower() != ".exe" or not _SETUP_ASSET_RE.fullmatch(src.name):
            return {
                "ok": False,
                "message": (
                    "The installed version requires FB2-Repair-Studio-Setup-v*-win64.exe. Open the release page."
                    if clean_lang == "en"
                    else "Для установленной версии нужен FB2-Repair-Studio-Setup-v*-win64.exe. Откройте страницу релиза."
                ),
            }
        try:
            validate_windows_pe(src)
        except ValueError as exc:
            return _verification_failure(exc, lang=clean_lang)
        command = build_inno_setup_command(src, pid=target_pid, relaunch=relaunch)
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "restarting": True,
                "mode": "installed",
                "install_mode": install_mode,
                "installer_mode": "inno-setup",
                "command": command,
                "creationflags": flags,
                "target_exe": str(target_exe),
            }
        try:
            subprocess.Popen(
                command,
                cwd=str(stage_dir),
                creationflags=flags,
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            _log.error("OTA: не удалось запустить установщик Inno Setup: %s", exc)
            return update_failure("update_installer_failed", detail=str(exc), failed_step="install")
        return {
            "ok": True,
            "restarting": True,
            "mode": "installed",
            "install_mode": install_mode,
            "installer_mode": "inno-setup",
            "command": command,
            "target_exe": str(target_exe),
        }

    if _SETUP_ASSET_RE.fullmatch(src.name):
        return {
            "ok": False,
            "message": "Setup.exe предназначен для установленной версии. Для портативной сборки скачайте win64.zip.",
        }

    try:
        if src.suffix.lower() == ".zip":
            unpack_dir = Path(tempfile.mkdtemp(prefix="unpacked-", dir=stage_dir))
            _extract_update_zip(src, unpack_dir)
            found_exe = _find_exe_in_extracted_dir(unpack_dir, target_exe.name)
            if found_exe is None:
                return update_failure(
                    "update_package_corrupt",
                    detail="Внутри ZIP-архива не найден исполняемый файл (.exe)",
                    failed_step="verify",
                )
            validate_windows_pe(found_exe)
            staged_exe = found_exe
        elif src.suffix.lower() == ".exe":
            validate_windows_pe(src)
            staged_exe = src
        else:
            return update_failure(
                "update_package_corrupt",
                detail=f"Неподдерживаемый формат файла обновления: {src.suffix}",
                failed_step="verify",
            )
    except (ValueError, zipfile.BadZipFile, OSError) as exc:
        return _verification_failure(exc)

    staged_app_dir = staged_exe.parent
    target_app_dir = target_exe.parent
    staged_is_onedir = _is_onedir_exe(staged_exe)
    target_is_onedir = _is_onedir_exe(target_exe)
    update_mode = "onefile"
    installer_mode = "onefile"
    destination_dir: Path | None = None
    backup_dir: Path | None = None
    backup_exe: Path | None = None
    staged_dir_for_script: Path | None = None
    launch_exe = target_exe
    if staged_is_onedir:
        update_mode = "onedir"
        staged_dir_for_script = staged_app_dir
        if target_is_onedir:
            installer_mode = "onedir-replace"
            destination_dir = target_app_dir
            backup_dir = _unique_sibling_dir(target_app_dir.with_name(target_app_dir.name + ".backup-old"))
        else:
            installer_mode = "onedir-new"
            destination_dir = _unique_sibling_dir(target_exe.with_name(target_exe.stem + "_app"))
        launch_exe = destination_dir / staged_exe.name
    elif target_is_onedir:
        return {
            "ok": False,
            "message": "Пакет обновления не содержит папку _internal и не подходит для onedir-версии. Скачайте полный архив релиза вручную.",
        }
    else:
        backup_exe = _unique_sibling_dir(stage_dir / f"old-{target_exe.name}.bak")

    script_content = build_windows_installer_script(
        pid=target_pid,
        current_exe=target_exe,
        staged_exe=staged_exe,
        stage_dir=stage_dir,
        mode=installer_mode,
        target_dir=destination_dir,
        staged_dir=staged_dir_for_script,
        backup_dir=backup_dir,
        backup_exe=backup_exe,
        launch_exe=launch_exe,
    )
    script_path = stage_dir / "apply_update.ps1"
    script_path.write_text(script_content, encoding="utf-8-sig")

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "mode": update_mode,
            "installer_mode": installer_mode,
            "script_path": str(script_path),
            "script_text": script_content,
            "staged_exe": str(staged_exe),
            "staged_dir": str(staged_dir_for_script) if staged_dir_for_script else None,
            "target_exe": str(target_exe),
            "target_dir": str(destination_dir) if destination_dir else None,
            "launch_exe": str(launch_exe),
            "backup_dir": str(backup_dir) if backup_dir else None,
            "backup_exe": str(backup_exe) if backup_exe else None,
        }

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    try:
        subprocess.Popen(
            [
                _find_powershell(),
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-File",
                str(script_path),
                *([] if relaunch else ["-NoLaunch"]),
            ],
            cwd=str(stage_dir),
            creationflags=flags,
            close_fds=True,
        )
    except OSError as exc:
        _log.error("OTA: не удалось запустить установщик обновления: %s", exc)
        return update_failure("update_installer_failed", detail=str(exc), failed_step="install")
    return {
        "ok": True,
        "restarting": True,
        "mode": update_mode,
        "installer_mode": installer_mode,
        "script_path": str(script_path),
        "target_exe": str(target_exe),
        "target_dir": str(destination_dir) if destination_dir else None,
        "launch_exe": str(launch_exe),
        "backup_dir": str(backup_dir) if backup_dir else None,
    }

