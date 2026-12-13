# -*- coding: utf-8 -*-
"""Бэкенд-слой Studio v2 поверх нетронутого движка FB2RepairEngine.

Добавляет:
- хранение настроек в %APPDATA%\\FB2RepairStudio\\settings.json с миграцией;
- расчёт оценочного времени (ETA) по скользящему среднему батчей и общему прогрессу;
- человекочитаемые карточки правок «Было → Стало» без сырого XML;
- настраиваемые timeout и batch_size для локальных моделей;
- рендер книги в чистый HTML с обложкой из <binary>.
"""

from __future__ import annotations

import base64
import concurrent.futures
import difflib
import hashlib
import html
import io
import json
import os
import posixpath
import re
import shutil
import sys
import copy
import email.utils
import textwrap
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

from lxml import etree
from lxml import html as lxml_html
from PIL import Image

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import ai_providers as aip  # noqa: E402
import diagnostics  # noqa: E402
import fb2_preview as pv  # noqa: E402
import fb2_repair_app as core  # noqa: E402
import fb2_schema as fbs  # noqa: E402
import library_store as lib_store  # noqa: E402
import proofread_guard as pg  # noqa: E402

NS_FB2 = core.NS_FB2
NS_XLINK = core.NS_XLINK
F = core.F
L_HREF = core.L_HREF
FB2_EXTS = core.FB2_EXTS
IMPORT_EXTS = core.IMPORT_EXTS
ALL_EXTS = core.ALL_EXTS
XML_DECL_RE = core.XML_DECL_RE

DEFAULT_BASE_URL = "http://127.0.0.1:1337/v1"

SERVER_PRESETS = (
    {"label": "Atomic Chat", "port": ":1337", "url": "http://127.0.0.1:1337/v1"},
    {"label": "LM Studio", "port": ":1234", "url": "http://127.0.0.1:1234/v1"},
    {"label": "Ollama", "port": ":11434", "url": "http://127.0.0.1:11434/v1"},
)

DEFAULT_SETTINGS_V2 = {
    "active_provider": "local",
    "providers": aip.default_providers_config(),
    "base_url": DEFAULT_BASE_URL,
    "api_key": "",
    "model": "",
    "use_ai": True,
    "timeout": 120,
    "batch_size": 25,
    "auto_connect": True,
    "fast_no_think": True,
    "proofread_mode": "smart",
    "verify_review_edits": True,
    "ai_concurrency": 1,
    "custom_dictionary": [],
    "save_mode": "library",
    "library_dir": str(lib_store.get_default_library_output_dir()),
    "backup_source": True,
    "check_updates_on_start": True,
    "ai_arbiter_enabled": True,
}


# ---------------------------------------------------------------------------
# Постоянное хранение настроек в %APPDATA%
# ---------------------------------------------------------------------------

def get_user_settings_path(legacy_dir: Path | None = None) -> Path:
    """Возвращает путь %APPDATA%\\FB2RepairStudio\\settings.json с одноразовой миграцией."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        target = Path(appdata) / "FB2RepairStudio" / "settings.json"
    else:
        target = Path.home() / ".fb2_repair_studio" / "settings.json"

    if not target.exists() and legacy_dir is not None:
        legacy_file = Path(legacy_dir) / "settings.json"
        if legacy_file.is_file():
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(legacy_file, target)
            except OSError:
                pass
    return target


def get_checkpoints_dir() -> Path:
    """Возвращает каталог чекпоинтов корректуры в %APPDATA%."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "FB2RepairStudio" / "checkpoints"
    return Path.home() / ".fb2_repair_studio" / "checkpoints"


_CHECKPOINT_SHA_CACHE: dict[tuple[str, int, int], str] = {}


def _legacy_checkpoint_sig(path: Path) -> str:
    p = Path(path)
    try:
        st = p.stat()
        return f"{p.resolve()}|{st.st_size}|{st.st_mtime_ns}"
    except OSError:
        return str(p)


def _file_sha256(path: Path) -> str:
    """Потоковый SHA-256 файла с небольшим stat-кэшем для повторных обращений."""
    p = Path(path)
    st = p.stat()
    cache_key = (str(p.resolve()), st.st_size, st.st_mtime_ns)
    cached = _CHECKPOINT_SHA_CACHE.get(cache_key)
    if cached:
        return cached
    digest = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    value = digest.hexdigest()
    if len(_CHECKPOINT_SHA_CACHE) > 128:
        _CHECKPOINT_SHA_CACHE.clear()
    _CHECKPOINT_SHA_CACHE[cache_key] = value
    return value


def make_checkpoint_sig(path: Path) -> str:
    """Возвращает SHA-256 содержимого исходного файла для чекпоинта v3."""
    try:
        return _file_sha256(Path(path))
    except OSError:
        return "sha256:" + hashlib.sha256(str(Path(path).resolve()).encode("utf-8", errors="ignore")).hexdigest()


def make_checkpoint_preset_sig(
    mode: str,
    batch_size: int | None = None,
    *,
    custom_dictionary: list[str] | None = None,
    verify_review_edits: bool = True,
    ai_arbiter_enabled: bool = True,
    arbiter_threshold: int = 15,
    concurrency: int = 1,
) -> str:
    """Канонический отпечаток пресета, влияющего на разбиение и восстановление порций."""
    preset = {
        "mode": "full" if str(mode or "smart").lower() == "full" else "smart",
        "batch_size": max(10, min(60, int(batch_size or 25))),
        "custom_dictionary": sorted({str(x or "").strip() for x in (custom_dictionary or []) if str(x or "").strip()}),
        "verify_review_edits": bool(verify_review_edits),
        "ai_arbiter_enabled": bool(ai_arbiter_enabled),
        "arbiter_threshold": int(arbiter_threshold or 0),
        "concurrency": max(1, min(4, int(concurrency or 1))),
    }
    return hashlib.sha256(json.dumps(preset, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def get_proofread_checkpoint_path(
    path: Path,
    checkpoint_dir: Path | None = None,
    *,
    preset_sig: str | None = None,
) -> Path:
    """Возвращает путь чекпоинта; при заданном пресете ключ строится от SHA файла и пресета."""
    base_dir = Path(checkpoint_dir) if checkpoint_dir is not None else get_checkpoints_dir()
    if preset_sig:
        try:
            source_sha = _file_sha256(Path(path))
        except OSError:
            source_sha = make_checkpoint_sig(path)
        key = hashlib.sha256(f"{source_sha}|{preset_sig}".encode("utf-8")).hexdigest()[:32]
        return base_dir / f"proofread_{key}.json"
    key = hashlib.sha1(str(Path(path).resolve()).encode("utf-8", errors="ignore")).hexdigest()[:20]
    return base_dir / f"proofread_{key}.json"


def _checkpoint_payload_matches(
    data: dict,
    path: Path,
    *,
    mode: str | None = None,
    preset_sig: str | None = None,
) -> bool:
    if not isinstance(data, dict):
        return False
    try:
        current_sha = _file_sha256(Path(path))
    except OSError:
        return False
    source_sha = str(data.get("source_sha256") or "").strip().lower()
    source_sig = str(data.get("source_sig") or "").strip()
    if source_sha:
        if source_sha != current_sha:
            return False
    elif source_sig not in {current_sha, "sha256:" + current_sha, _legacy_checkpoint_sig(path)}:
        return False
    if mode is not None and str(data.get("proofread_mode") or "") != mode:
        return False
    # Legacy-чекпоинты пресета не имеют и допускаются при совпадении режима.
    if preset_sig and data.get("preset_sig") and str(data.get("preset_sig")) != preset_sig:
        return False
    return True


def _iter_checkpoint_payloads(checkpoint_dir: Path | None = None):
    base_dir = Path(checkpoint_dir) if checkpoint_dir is not None else get_checkpoints_dir()
    if not base_dir.is_dir():
        return
    files = sorted(base_dir.glob("proofread_*.json"), key=lambda p: p.stat().st_mtime if p.exists() else 0)
    for cp in files:
        try:
            data = json.loads(cp.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(data, dict):
            yield cp, data


def _newest_checkpoint(
    path: Path,
    checkpoint_dir: Path | None = None,
    *,
    mode: str | None = None,
    preset_sig: str | None = None,
) -> tuple[Path, dict] | None:
    found = None
    for cp, data in _iter_checkpoint_payloads(checkpoint_dir):
        if _checkpoint_payload_matches(data, path, mode=mode, preset_sig=preset_sig):
            found = (cp, data)
    return found


def get_proofread_checkpoint_info(
    path: Path,
    checkpoint_dir: Path | None = None,
    *,
    preset_sig: str | None = None,
) -> dict | None:
    """Возвращает метаданные прогресса чекпоинта, включая счётчики порций."""
    try:
        found = _newest_checkpoint(path, checkpoint_dir=checkpoint_dir, preset_sig=preset_sig)
        if not found:
            return None
        _cp, data = found
        done = int(data.get("completed_batches", 0) or 0)
        total = int(data.get("total_batches", 0) or 0)
        if done <= 0 or total <= 0:
            return None
        done = min(done, total)
        updated_at = float(data.get("updated_at") or 0.0)
        if updated_at and time.time() - updated_at > 7 * 24 * 3600:
            return None
        pct = max(1, min(99, int(round((done / total) * 100)) if total else 0))
        return {
            "completed_batches": done,
            "total_batches": total,
            "pct": pct,
            "updated_at": updated_at,
            "proofread_mode": str(data.get("proofread_mode") or ""),
            "preset_sig": str(data.get("preset_sig") or ""),
            "version": int(data.get("version") or 0),
            "text": f"Найден сохранённый прогресс ({done} из {total} порций)",
        }
    except Exception:
        return None


def has_proofread_checkpoint(path: Path, checkpoint_dir: Path | None = None) -> bool:
    """Проверяет наличие сохранённого чекпоинта корректуры для файла."""
    return get_proofread_checkpoint_info(path, checkpoint_dir=checkpoint_dir) is not None


def get_proofread_checkpoint_pct(path: Path, checkpoint_dir: Path | None = None) -> int | None:
    """Возвращает процент прогресса сохранённого чекпоинта (или None, если его нет)."""
    info = get_proofread_checkpoint_info(path, checkpoint_dir=checkpoint_dir)
    return int(info["pct"]) if info else None


def load_proofread_checkpoint(
    path: Path,
    mode: str,
    checkpoint_dir: Path | None = None,
    *,
    preset_sig: str | None = None,
) -> dict | None:
    """Загружает валидный чекпоинт корректуры, если файл, режим и пресет совпадают."""
    try:
        found = _newest_checkpoint(path, checkpoint_dir=checkpoint_dir, mode=mode, preset_sig=preset_sig)
        if not found:
            return None
        _cp, data = found
        updated_at = float(data.get("updated_at") or 0.0)
        if updated_at and time.time() - updated_at > 7 * 24 * 3600:
            return None
        return data
    except Exception:
        return None


def save_proofread_checkpoint(
    path: Path,
    payload: dict,
    checkpoint_dir: Path | None = None,
    *,
    preset_sig: str | None = None,
) -> None:
    """Атомарно сохраняет прогресс корректуры на диск."""
    try:
        data = dict(payload or {})
        data.setdefault("version", 3)
        if data.get("version", 0) < 3:
            data["version"] = 3
        try:
            data.setdefault("source_sha256", _file_sha256(Path(path)))
        except OSError:
            pass
        data.setdefault("source_sig", data.get("source_sha256") or make_checkpoint_sig(path))
        eff_preset = str(preset_sig or data.get("preset_sig") or "")
        if eff_preset:
            data["preset_sig"] = eff_preset
        data.setdefault("updated_at", time.time())
        cp = get_proofread_checkpoint_path(path, checkpoint_dir=checkpoint_dir, preset_sig=eff_preset or None)
        cp.parent.mkdir(parents=True, exist_ok=True)
        tmp = cp.with_name(cp.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, cp)
    except Exception:
        pass


def clear_proofread_checkpoint(
    path: Path,
    checkpoint_dir: Path | None = None,
    *,
    preset_sig: str | None = None,
) -> None:
    """Удаляет чекпоинты файла; без пресета очищает все пресеты этого исходника."""
    try:
        targets: set[Path] = {get_proofread_checkpoint_path(path, checkpoint_dir=checkpoint_dir)}
        if preset_sig:
            targets.add(get_proofread_checkpoint_path(path, checkpoint_dir=checkpoint_dir, preset_sig=preset_sig))
        for cp, data in list(_iter_checkpoint_payloads(checkpoint_dir)):
            if _checkpoint_payload_matches(data, path, preset_sig=preset_sig):
                targets.add(cp)
        for cp in targets:
            try:
                if cp.is_file():
                    cp.unlink()
            except OSError:
                pass
    except Exception:
        pass


def cleanup_stale_checkpoints(
    checkpoint_dir: Path | None = None,
    *,
    max_age_days: int = 7,
    now_ts: float | None = None,
) -> int:
    """Удаляет брошенные чекпоинты старше заданного срока; возвращает число удалённых."""
    base_dir = Path(checkpoint_dir) if checkpoint_dir is not None else get_checkpoints_dir()
    if not base_dir.is_dir():
        return 0
    cutoff = float(now_ts if now_ts is not None else time.time()) - max(0, int(max_age_days)) * 24 * 3600
    removed = 0
    for cp in list(base_dir.glob("proofread_*.json")) + list(base_dir.glob("proofread_*.json.tmp")):
        try:
            stamp = cp.stat().st_mtime
            try:
                data = json.loads(cp.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("updated_at"):
                    stamp = float(data["updated_at"])
            except Exception:
                pass
            if stamp < cutoff:
                cp.unlink()
                removed += 1
        except OSError:
            continue
    return removed


class SettingsStoreV2:
    """Чтение и запись настроек Studio v2 (при path=None — только в памяти для тестов)."""

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path is not None else None
        self._data = copy.deepcopy(DEFAULT_SETTINGS_V2)

    @staticmethod
    def _sanitize(raw: dict) -> dict:
        out = copy.deepcopy(DEFAULT_SETTINGS_V2)
        if not isinstance(raw, dict):
            return out

        has_providers = isinstance(raw.get("providers"), dict)
        raw_providers = raw.get("providers") if has_providers else {}
        providers_clean = aip.default_providers_config()

        for pid in aip.PROVIDER_ORDER:
            src_p = raw_providers.get(pid) if isinstance(raw_providers.get(pid), dict) else {}
            p_url = str(src_p.get("base_url") or providers_clean[pid]["base_url"]).strip()
            p_url = aip.normalize_provider_url(pid, p_url)
            p_key = str(src_p.get("api_key") or "").strip()
            p_model = str(src_p.get("model") or "").strip()
            is_loc = aip.get_provider_def(pid).get("is_local", False)
            p_cache = aip.annotate_recommended(
                aip.sanitize_models_cache(src_p.get("models_cache") or [], is_local=is_loc),
                pid,
            )
            providers_clean[pid] = {
                "base_url": p_url,
                "api_key": p_key,
                "model": p_model,
                "models_cache": p_cache,
            }

        raw_active = str(raw.get("active_provider") or "").strip().lower()
        if raw_active in aip.PROVIDER_ORDER:
            active_pid = raw_active
        else:
            active_pid = aip.infer_provider_from_url(str(raw.get("base_url") or ""))
            if active_pid not in aip.PROVIDER_ORDER:
                active_pid = "local"

        # Миграция старого settings.json (без блока providers) и синхронизация активного провайдера
        if not has_providers:
            if "base_url" in raw:
                providers_clean[active_pid]["base_url"] = aip.normalize_provider_url(
                    active_pid, str(raw.get("base_url") or "")
                )
            if "api_key" in raw:
                providers_clean[active_pid]["api_key"] = str(raw.get("api_key") or "").strip()
            if "model" in raw:
                providers_clean[active_pid]["model"] = str(raw.get("model") or "").strip()
        else:
            if "base_url" in raw and str(raw.get("base_url") or "").strip():
                providers_clean[active_pid]["base_url"] = aip.normalize_provider_url(
                    active_pid, str(raw.get("base_url") or "")
                )
            if "api_key" in raw:
                providers_clean[active_pid]["api_key"] = str(raw.get("api_key") or "").strip()
            if "model" in raw:
                providers_clean[active_pid]["model"] = str(raw.get("model") or "").strip()

        out["active_provider"] = active_pid
        out["providers"] = providers_clean
        out["base_url"] = providers_clean[active_pid]["base_url"]
        out["api_key"] = providers_clean[active_pid]["api_key"]
        out["model"] = providers_clean[active_pid]["model"]

        if "use_ai" in raw:
            out["use_ai"] = bool(raw.get("use_ai"))
        if "auto_connect" in raw:
            out["auto_connect"] = bool(raw.get("auto_connect"))
        if "fast_no_think" in raw:
            out["fast_no_think"] = bool(raw.get("fast_no_think"))
        if "proofread_mode" in raw:
            mode = str(raw.get("proofread_mode") or "smart").strip().lower()
            out["proofread_mode"] = mode if mode in ("smart", "full") else "smart"
        if "verify_review_edits" in raw:
            out["verify_review_edits"] = bool(raw.get("verify_review_edits"))
        if "save_mode" in raw:
            sm = str(raw.get("save_mode") or "library").strip().lower()
            out["save_mode"] = sm if sm in ("library", "sidecar", "overwrite") else "library"
        if "library_dir" in raw:
            ld = str(raw.get("library_dir") or "").strip()
            out["library_dir"] = ld if ld else str(lib_store.get_default_library_output_dir())
        if "backup_source" in raw:
            out["backup_source"] = bool(raw.get("backup_source"))
        if "check_updates_on_start" in raw:
            out["check_updates_on_start"] = bool(raw.get("check_updates_on_start"))
        if "ai_arbiter_enabled" in raw:
            out["ai_arbiter_enabled"] = bool(raw.get("ai_arbiter_enabled"))
        try:
            c_val = int(raw.get("ai_concurrency", out["ai_concurrency"]))
            out["ai_concurrency"] = max(1, min(4, c_val))
        except (TypeError, ValueError):
            pass
        if "custom_dictionary" in raw:
            raw_dict = raw.get("custom_dictionary")
            cleaned_terms: list[str] = []
            if isinstance(raw_dict, list):
                for term in raw_dict:
                    t = " ".join(str(term or "").split()).strip()
                    if t and t not in cleaned_terms:
                        cleaned_terms.append(t)
                        if len(cleaned_terms) >= 500:
                            break
            out["custom_dictionary"] = cleaned_terms
        try:
            t_val = int(raw.get("timeout", out["timeout"]))
            out["timeout"] = max(15, min(600, t_val))
        except (TypeError, ValueError):
            pass
        try:
            b_val = int(raw.get("batch_size", out["batch_size"]))
            out["batch_size"] = max(5, min(60, b_val))
        except (TypeError, ValueError):
            pass
        return out

    def load(self) -> dict:
        if self.path is not None and self.path.is_file():
            try:
                parsed = json.loads(self.path.read_text(encoding="utf-8"))
                self._data = self._sanitize(parsed)
                return copy.deepcopy(self._data)
            except Exception:
                pass
        self._data = copy.deepcopy(DEFAULT_SETTINGS_V2)
        return copy.deepcopy(self._data)

    def save(self, patch: dict) -> dict:
        p = dict(patch or {})
        merged = copy.deepcopy(self._data)
        prev_active = str(merged.get("active_provider") or "local").strip().lower()
        new_active = str(p.get("active_provider") or prev_active).strip().lower()
        if new_active not in aip.PROVIDER_ORDER:
            new_active = prev_active

        if "providers" in p and isinstance(p["providers"], dict):
            cur_provs = merged.get("providers") or aip.default_providers_config()
            for pid, pval in p["providers"].items():
                if pid in cur_provs and isinstance(pval, dict):
                    updated = dict(cur_provs[pid])
                    updated.update(pval)
                    cur_provs[pid] = updated
            merged["providers"] = cur_provs
            p.pop("providers", None)

        merged.update(p)

        # Если сменили active_provider без явной передачи top-level полей, подставляем их из нового провайдера
        if new_active != prev_active:
            target_p = (merged.get("providers") or {}).get(new_active) or {}
            if "base_url" not in p:
                merged["base_url"] = target_p.get("base_url") or aip.get_provider_def(new_active)["default_url"]
            if "api_key" not in p:
                merged["api_key"] = target_p.get("api_key", "")
            if "model" not in p:
                merged["model"] = target_p.get("model", "")

        self._data = self._sanitize(merged)
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(
                    json.dumps(self._data, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except OSError:
                pass
        return copy.deepcopy(self._data)


# ---------------------------------------------------------------------------
# Оценка оставшегося времени (ETA)
# ---------------------------------------------------------------------------

def format_eta_ru(seconds: float | None) -> str:
    """Форматирует остаток времени в понятном виде на русском."""
    if seconds is None:
        return "расчёт…"
    sec = max(0, int(round(seconds)))
    if sec < 5:
        return "~менее 5 сек"
    if sec < 60:
        return f"~{sec} сек"
    mins, rem_s = divmod(sec, 60)
    if mins < 60:
        return f"~{mins} мин {rem_s:02d} сек"
    hrs, rem_m = divmod(mins, 60)
    return f"~{hrs} ч {rem_m:02d} мин"


class ETATracker:
    """Динамический поэтапный расчёт оценочного времени по скорости батчей."""

    def __init__(self):
        self._started_at: float | None = None
        self._ema_batch_sec: float | None = None
        self._batches_done: int = 0
        self._batches_total: int = 0
        self._expecting_ai_batches: bool = False
        self._active_stage: str = ""
        self._batch_started_at: float | None = None

    def reset(self, *, expecting_ai_batches: bool = False) -> None:
        self._started_at = time.monotonic()
        self._ema_batch_sec = None
        self._batches_done = 0
        self._batches_total = 0
        self._expecting_ai_batches = bool(expecting_ai_batches)
        self._active_stage = ""
        self._batch_started_at = None

    def start_batch(self, stage_id: str, batch_idx: int, batch_total: int) -> None:
        st = str(stage_id or "").strip()
        if st and st != self._active_stage:
            self._active_stage = st
            self._ema_batch_sec = None
            self._batches_done = max(0, int(batch_idx) - 1)
        self._batches_total = max(self._batches_done, int(batch_total))
        self._batch_started_at = time.monotonic()

    def record_batch(
        self,
        duration_sec: float,
        batch_idx: int,
        batch_total: int,
        stage_id: str = "",
    ) -> None:
        dur = max(0.05, float(duration_sec))
        st = str(stage_id or "").strip()
        if st and self._active_stage and st != self._active_stage:
            self._active_stage = st
            self._ema_batch_sec = None
        elif st and not self._active_stage:
            self._active_stage = st
        if self._ema_batch_sec is None:
            self._ema_batch_sec = dur
        else:
            self._ema_batch_sec = 0.45 * dur + 0.55 * self._ema_batch_sec
        self._batches_done = max(0, int(batch_idx))
        self._batches_total = max(self._batches_done, int(batch_total))
        self._batch_started_at = None

    def estimate(self, overall_frac: float) -> tuple[int | None, str]:
        if self._started_at is None:
            return None, "расчёт…"
        frac = max(0.0, min(1.0, float(overall_frac)))
        if frac >= 0.995:
            return 0, "завершается…"

        if self._active_stage or self._batches_total > 0:
            if self._ema_batch_sec is None:
                return None, "расчёт…"
            rem_batches = max(0, self._batches_total - self._batches_done)
            if rem_batches == 0:
                return (0, "завершается…") if frac >= 0.96 else (None, "расчёт…")
            if self._batch_started_at is not None:
                in_flight = max(0.0, time.monotonic() - self._batch_started_at)
                eff = (
                    max(self._ema_batch_sec, in_flight * 1.15)
                    if in_flight > self._ema_batch_sec
                    else self._ema_batch_sec
                )
                est = max(3.0, eff - in_flight) + max(0, rem_batches - 1) * eff
            else:
                est = rem_batches * self._ema_batch_sec
            est_int = max(1, int(round(est)))
            return est_int, format_eta_ru(est_int)

        if self._expecting_ai_batches:
            return None, "расчёт…"

        elapsed = max(0.0, time.monotonic() - self._started_at)
        if elapsed >= 2.0 and frac >= 0.05:
            rem_overall = elapsed * (1.0 - frac) / frac
            est_int = max(1, int(round(rem_overall)))
            return est_int, format_eta_ru(est_int)
        return None, "расчёт…"


# ---------------------------------------------------------------------------
# Импорт EPUB v2 (ФИО, обложка, аннотация, язык, toc.ncx) и нормализация FB2
# ---------------------------------------------------------------------------

_CONTENT_BLOCK_TAGS = {"p", "poem", "subtitle", "cite", "empty-line", "table"}
_SEC_HEADER_TAGS = {"title", "epigraph", "annotation"}

_STRUCTURAL_HEADING_RE = re.compile(
    r"^(?:(?:глава|часть|книга|том|раздел|пролог|эпилог|примечани\w*|интерлюдия|"
    r"шаг|акт|сцена|предисловие|послесловие|введение|заключение|от\s+автора|"
    r"chapter|part|book|prologue|epilogue)\b|"
    r"\d+[.)](?:\s|$)|"
    r"[IVXLC]{1,6}[.)](?:\s|$))",
    re.IGNORECASE,
)


def parse_author_name(creator: str) -> tuple[str, str, str]:
    """Разбирает строку автора в кортеж (first_name, middle_name, last_name)."""
    raw = " ".join(str(creator or "").split()).strip()
    if not raw:
        return "", "", ""
    if "," in raw:
        last_part, rest = [x.strip() for x in raw.split(",", 1)]
        words = rest.split()
        if not words:
            return "", "", last_part
        if len(words) == 1:
            return words[0], "", last_part
        return words[0], " ".join(words[1:]), last_part
    words = raw.split()
    if len(words) == 1:
        return "", "", words[0]
    if len(words) == 2:
        return words[0], "", words[1]
    return words[0], " ".join(words[1:-1]), words[-1]


def _local_name(tag) -> str:
    return etree.QName(tag).localname.lower() if isinstance(tag, str) else ""


def _resolve_zip_member(base_dir: str, href: str, exact_names: set[str], lower_map: dict[str, str]) -> str | None:
    """Нормализует относительный путь внутри ZIP EPUB и находит реальное имя файла."""
    clean = unquote((href or "").split("#", 1)[0]).strip().replace("\\", "/")
    if not clean:
        return None
    if clean.startswith("/"):
        joined = clean.lstrip("/")
    elif base_dir and base_dir != ".":
        joined = posixpath.normpath(posixpath.join(base_dir, clean))
    else:
        joined = posixpath.normpath(clean)
    joined = joined.lstrip("./")
    if joined in exact_names:
        return joined
    return lower_map.get(joined.lower())


def _split_container_by_targets(container: etree._Element, targets: list[etree._Element]) -> int:
    """Преобразует указанные <p> в заголовки <section><title><p>…</p></title>…"""
    if not targets:
        return 0
    target_set = set(targets)
    plan: list[tuple[etree._Element, list[etree._Element]]] = []
    cur: tuple[etree._Element, list[etree._Element]] | None = None
    for ch in list(container):
        if _local_name(ch.tag) == "p" and ch in target_set:
            cur = (ch, [])
            plan.append(cur)
        elif cur is not None:
            cur[1].append(ch)
    if not plan:
        return 0

    made = 0
    first_hp = plan[0][0]
    parent_tag = _local_name(container.tag)
    first_idx = container.index(first_hp)
    leading = [
        ch for ch in list(container)[:first_idx]
        if _local_name(ch.tag) in _CONTENT_BLOCK_TAGS
    ]

    for hp, elems in reversed(plan):
        idx = container.index(hp)
        sec = etree.Element(f"{F}section")
        title_el = etree.SubElement(sec, f"{F}title")
        tp = etree.SubElement(title_el, f"{F}p")
        tp.text = (hp.text or "").strip()
        for sub in list(hp):
            hp.remove(sub)
            tp.append(sub)
        tail_txt = (hp.tail or "").strip() if isinstance(hp.tail, str) else ""
        container.remove(hp)
        container.insert(idx, sec)
        if tail_txt:
            orphan = etree.Element(f"{F}p")
            orphan.text = tail_txt
            sec.append(orphan)
        for el in elems:
            sec.append(el)
        made += 1

    # Если перед первой выделенной главой внутри parent-секции остались <p>, изолируем их в <section>
    if parent_tag == "section" and leading and any(_local_name(c.tag) == "section" for c in container):
        pre_sec = etree.Element(f"{F}section")
        insert_pos = container.index(leading[0])
        for el in leading:
            container.remove(el)
            pre_sec.append(el)
        container.insert(insert_pos, pre_sec)
    return made


def _is_section_truly_empty(sec: etree._Element) -> bool:
    if any(ch.tag and _local_name(ch.tag) in ("image", "table") for ch in sec.iter()):
        return False
    return not "".join(sec.itertext()).strip()


def normalize_fb2_sections(root: etree._Element | None) -> int:
    """Приводит дерево секций <body> к строгой схеме FB2 2.0 без потери текста."""
    if root is None:
        return 0
    bodies = [el for el in root if _local_name(el.tag) == "body"]
    if not bodies:
        bodies = [el for el in root.iter() if _local_name(el.tag) == "body"]

    changes = 0
    for body in bodies:
        for _ in range(10):
            pass_changed = False

            # 1. Удаление полностью пустых <section> (оставляем минимум 1 в <body>)
            for sec in list(body.iter(f"{F}section")):
                parent = sec.getparent()
                if parent is None:
                    continue
                if parent is body and sum(1 for c in body if _local_name(c.tag) == "section") <= 1:
                    continue
                if _is_section_truly_empty(sec):
                    parent.remove(sec)
                    changes += 1
                    pass_changed = True

            # 2. Разворачивание пустых обёрток <section><section>...</section></section>
            for sec in list(body.iter(f"{F}section")):
                parent = sec.getparent()
                if parent is None or sec.get("id"):
                    continue
                children = list(sec)
                if not children:
                    continue
                tags = [_local_name(c.tag) for c in children]
                if not any(t in _SEC_HEADER_TAGS for t in tags) and all(t == "section" for t in tags):
                    idx = parent.index(sec)
                    for sub in children:
                        sec.remove(sub)
                        parent.insert(idx, sub)
                        idx += 1
                    parent.remove(sec)
                    changes += 1
                    pass_changed = True

            # 3. Устранение смешивания <p>/блоков и <section> внутри одного <section>
            for sec in list(body.iter(f"{F}section")):
                children = list(sec)
                has_sec = any(_local_name(c.tag) == "section" for c in children)
                has_block = any(_local_name(c.tag) in _CONTENT_BLOCK_TAGS for c in children)
                if not (has_sec and has_block):
                    continue

                header_elems: list[etree._Element] = []
                rest: list[etree._Element] = []
                in_header = True
                for ch in children:
                    tn = _local_name(ch.tag)
                    if in_header and (tn in _SEC_HEADER_TAGS or tn == "image"):
                        header_elems.append(ch)
                    else:
                        in_header = False
                        rest.append(ch)

                new_children: list[etree._Element] = list(header_elems)
                run_buf: list[etree._Element] = []
                for ch in rest:
                    if _local_name(ch.tag) == "section":
                        if run_buf:
                            sub = etree.Element(f"{F}section")
                            for b in run_buf:
                                sec.remove(b)
                                sub.append(b)
                            new_children.append(sub)
                            run_buf.clear()
                        sec.remove(ch)
                        new_children.append(ch)
                    else:
                        run_buf.append(ch)
                if run_buf:
                    sub = etree.Element(f"{F}section")
                    for b in run_buf:
                        sec.remove(b)
                        sub.append(b)
                    new_children.append(sub)

                for h in header_elems:
                    sec.remove(h)
                for item in new_children:
                    sec.append(item)
                changes += 1
                pass_changed = True

            # 4. Оборачивание прямых блоков <p>/... в <body> внутрь <section>
            b_children = list(body)
            need_wrap = any(_local_name(c.tag) in _CONTENT_BLOCK_TAGS for c in b_children)
            if need_wrap:
                rebuilt: list[etree._Element] = []
                run_buf = []
                in_header = True
                for ch in b_children:
                    tn = _local_name(ch.tag)
                    if in_header and (tn in _SEC_HEADER_TAGS or tn == "image"):
                        body.remove(ch)
                        rebuilt.append(ch)
                        continue
                    in_header = False
                    if tn == "section":
                        if run_buf:
                            sub = etree.Element(f"{F}section")
                            for b in run_buf:
                                body.remove(b)
                                sub.append(b)
                            rebuilt.append(sub)
                            run_buf.clear()
                        body.remove(ch)
                        rebuilt.append(ch)
                    else:
                        run_buf.append(ch)
                if run_buf:
                    sub = etree.Element(f"{F}section")
                    for b in run_buf:
                        body.remove(b)
                        sub.append(b)
                    rebuilt.append(sub)
                for item in rebuilt:
                    body.append(item)
                changes += 1
                pass_changed = True

            # 5. Склейка хвостовых безымянных плоских <section> к предыдущей озаглавленной плоской <section>
            containers = [body] + list(body.iter(f"{F}section"))
            for cont in containers:
                secs = [c for c in cont if _local_name(c.tag) == "section"]
                if len(secs) < 2:
                    continue
                prev_sec: etree._Element | None = None
                for cur in secs:
                    cur_tags = {_local_name(c.tag) for c in cur}
                    cur_is_flat_untitled = (
                        not cur.get("id")
                        and not (cur_tags & _SEC_HEADER_TAGS)
                        and "section" not in cur_tags
                    )
                    if cur_is_flat_untitled and prev_sec is not None:
                        prev_tags = {_local_name(c.tag) for c in prev_sec}
                        prev_eligible = (
                            "title" in prev_tags
                            and "section" not in prev_tags
                            and bool(prev_tags & _CONTENT_BLOCK_TAGS)
                        )
                        if prev_eligible:
                            for ch in list(cur):
                                cur.remove(ch)
                                prev_sec.append(ch)
                            cont.remove(cur)
                            changes += 1
                            pass_changed = True
                            continue
                    prev_sec = cur

            if not pass_changed:
                break
    return changes


def _clean_description_text(el: etree._Element) -> str:
    raw_txt = "".join(el.itertext()).strip()
    if "<" in raw_txt and ">" in raw_txt:
        try:
            doc = lxml_html.fromstring(raw_txt)
            raw_txt = " ".join("".join(doc.itertext()).split())
        except Exception:
            pass
    return re.sub(r"\s+", " ", raw_txt).strip()


def _detect_image_mime_and_ext(img_bytes: bytes, fallback_href: str = "") -> tuple[str, str] | None:
    try:
        im = Image.open(io.BytesIO(img_bytes))
        fmt = (im.format or "").upper()
        im.verify()
    except Exception:
        return None
    mapping = {
        "JPEG": ("image/jpeg", "jpg"),
        "PNG": ("image/png", "png"),
        "GIF": ("image/gif", "gif"),
        "WEBP": ("image/webp", "webp"),
    }
    if fmt in mapping:
        return mapping[fmt]
    ext = Path(fallback_href).suffix.lower().lstrip(".")
    if ext == "png":
        return "image/png", "png"
    return "image/jpeg", "jpg"


def _epub_to_fb2_v2(raw: bytes, fallback_title: str = "Книга") -> str:
    """Улучшенный конвертер EPUB -> FB2 2.0 с обложкой, аннотацией, языком, ФИО и toc.ncx."""
    zf = zipfile.ZipFile(io.BytesIO(raw))
    names = zf.namelist()
    exact_names = set(names)
    lower_map = {n.lower(): n for n in names}

    def read_zip(name: str) -> bytes:
        return zf.read(name)

    opf_name = None
    if "META-INF/container.xml" in exact_names:
        try:
            cont = etree.fromstring(read_zip("META-INF/container.xml"))
            for rf in cont.iter():
                v = rf.get("full-path")
                if v and v.lower().endswith(".opf"):
                    opf_name = _resolve_zip_member("", v, exact_names, lower_map)
                    if opf_name:
                        break
        except Exception:
            pass
    if not opf_name:
        opf_cands = [n for n in names if n.lower().endswith(".opf")]
        opf_name = opf_cands[0] if opf_cands else None

    title = creator = description = lang = None
    cover_bytes: bytes | None = None
    cover_href = ""
    chapters: list[str] = []
    ncx_path: str | None = None
    items_by_id: dict[str, dict] = {}
    opf_dir = ""

    if opf_name and opf_name in exact_names:
        opf_dir = posixpath.dirname(opf_name)
        try:
            opf = etree.fromstring(read_zip(opf_name))
            cover_meta_id = ""
            for el in opf.iter():
                ln = _local_name(el.tag)
                if ln == "title" and title is None:
                    t = " ".join("".join(el.itertext()).split()).strip()
                    if t:
                        title = t
                elif ln == "creator" and creator is None:
                    c = " ".join("".join(el.itertext()).split()).strip()
                    if c:
                        creator = c
                elif ln == "description" and description is None:
                    d = _clean_description_text(el)
                    if d:
                        description = d
                elif ln == "language" and lang is None:
                    l_txt = " ".join("".join(el.itertext()).split()).strip()
                    if l_txt:
                        base_l = l_txt.split("-")[0].split("_")[0].strip().lower()
                        if base_l.isalpha() and 2 <= len(base_l) <= 3:
                            lang = base_l
                elif ln == "meta" and (el.get("name") or "").strip().lower() == "cover":
                    cover_meta_id = (el.get("content") or "").strip()
                elif ln == "item":
                    iid = el.get("id") or ""
                    items_by_id[iid] = {
                        "id": iid,
                        "href": el.get("href") or "",
                        "media_type": (el.get("media-type") or "").strip().lower(),
                        "properties": (el.get("properties") or "").strip().lower(),
                    }

            # Порядок spine
            spine_el = next((e for e in opf.iter() if _local_name(e.tag) == "spine"), None)
            if spine_el is not None:
                toc_id = (spine_el.get("toc") or "").strip()
                if toc_id and toc_id in items_by_id:
                    ncx_path = _resolve_zip_member(opf_dir, items_by_id[toc_id]["href"], exact_names, lower_map)
                for ir in spine_el:
                    if _local_name(ir.tag) != "itemref":
                        continue
                    it = items_by_id.get(ir.get("idref") or "")
                    if it and it["href"]:
                        resolved = _resolve_zip_member(opf_dir, it["href"], exact_names, lower_map)
                        if resolved and resolved not in chapters:
                            chapters.append(resolved)

            if not ncx_path:
                for it in items_by_id.values():
                    if it["media_type"] == "application/x-dtbncx+xml" or it["href"].lower().endswith(".ncx"):
                        ncx_path = _resolve_zip_member(opf_dir, it["href"], exact_names, lower_map)
                        if ncx_path:
                            break

            # Приоритет выбора обложки: (a) meta cover, (b) cover-image property, (c) image с cover в id/href
            cover_item = items_by_id.get(cover_meta_id) if cover_meta_id else None
            if not cover_item:
                cover_item = next(
                    (it for it in items_by_id.values() if "cover-image" in it["properties"].split()),
                    None,
                )
            if not cover_item:
                cover_item = next(
                    (
                        it for it in items_by_id.values()
                        if it["media_type"].startswith("image/")
                        and ("cover" in it["id"].lower() or "cover" in it["href"].lower())
                    ),
                    None,
                )
            if cover_item:
                cov_member = _resolve_zip_member(opf_dir, cover_item["href"], exact_names, lower_map)
                if cov_member:
                    cover_bytes = read_zip(cov_member)
                    cover_href = cov_member
        except Exception:
            pass

    # Fallback для обложки: единственная картинка в архиве
    if cover_bytes is None:
        img_members = [n for n in names if n.lower().endswith((".jpg", ".jpeg", ".png", ".gif", ".webp"))]
        if len(img_members) == 1:
            cover_bytes = read_zip(img_members[0])
            cover_href = img_members[0]
        else:
            cov_cand = next((n for n in img_members if "cover" in Path(n).stem.lower()), None)
            if cov_cand:
                cover_bytes = read_zip(cov_cand)
                cover_href = cov_cand

    cover_info: tuple[str, str] | None = None
    if cover_bytes:
        cover_info = _detect_image_mime_and_ext(cover_bytes, cover_href)
        if cover_info is None:
            cover_bytes = None

    if not chapters:
        chapters = sorted(n for n in names if n.lower().endswith((".xhtml", ".html", ".htm")))

    # Разбор toc.ncx
    if not ncx_path:
        ncx_cands = [n for n in names if n.lower().endswith(".ncx")]
        ncx_path = ncx_cands[0] if ncx_cands else None

    toc_labels_by_file: dict[str, list[str]] = {}
    if ncx_path and ncx_path in exact_names:
        ncx_dir = posixpath.dirname(ncx_path)
        try:
            ncx_root = etree.fromstring(read_zip(ncx_path))
            for np_el in ncx_root.findall(".//{*}navPoint"):
                nl = np_el.find("{*}navLabel")
                ct = np_el.find("{*}content")
                if nl is None or ct is None:
                    continue
                lbl = " ".join("".join(nl.itertext()).split()).strip()
                src = ct.get("src") or ""
                target_file = _resolve_zip_member(ncx_dir, src, exact_names, lower_map)
                if lbl and target_file:
                    bucket = toc_labels_by_file.setdefault(target_file, [])
                    if not bucket or bucket[-1] != lbl:
                        bucket.append(lbl)
        except Exception:
            pass

    sections: list[etree._Element] = []
    total_ch = len(chapters)
    for ch_idx, ch_name in enumerate(chapters):
        try:
            data = read_zip(ch_name)
        except KeyError:
            continue
        secs, _pt = core._html_to_sections(data.decode("utf-8", "replace"))
        secs = [s for s in secs if not _is_section_truly_empty(s)]
        if not secs:
            continue

        tmp_wrap = etree.Element(f"{F}body")
        for s in secs:
            tmp_wrap.append(s)

        expected = list(toc_labels_by_file.get(ch_name, []))
        # Собираем <p>, не входящие в <title>, с нормализованным текстом
        all_ps = [
            p for p in tmp_wrap.iter(f"{F}p")
            if not any(_local_name(a.tag) == "title" for a in p.iterancestors())
        ]
        existing_titles = {
            " ".join("".join(t.itertext()).split()).casefold()
            for t in tmp_wrap.iter(f"{F}title")
        }

        targets: list[etree._Element] = []
        cursor = 0
        for lbl in expected:
            key = lbl.casefold()
            if key in existing_titles:
                continue
            for idx_p in range(cursor, len(all_ps)):
                ptxt = " ".join("".join(all_ps[idx_p].itertext()).split()).casefold()
                if ptxt == key:
                    targets.append(all_ps[idx_p])
                    cursor = idx_p + 1
                    break

        # В конце книги первый абзац «Примечания» / «Примечания и сноски» также считаем заголовком
        if ch_idx >= max(0, total_ch - 3) and all_ps:
            first_p = all_ps[0]
            first_txt = " ".join("".join(first_p.itertext()).split()).casefold()
            if first_txt in ("примечания", "примечания и сноски") and first_p not in targets and first_txt not in existing_titles:
                targets.append(first_p)

        if targets:
            for container in [tmp_wrap] + list(tmp_wrap.iter(f"{F}section")):
                _split_container_by_targets(container, targets)

        sections.extend(list(tmp_wrap))

    if not sections:
        sections = [core._make_section()]

    # Сборка <FictionBook> в порядке строгой схемы FB2 2.0
    fb2 = etree.Element("FictionBook", nsmap={None: NS_FB2, "l": NS_XLINK})
    desc = etree.SubElement(fb2, f"{F}description")
    ti = etree.SubElement(desc, f"{F}title-info")

    au = etree.SubElement(ti, f"{F}author")
    first_n, middle_n, last_n = parse_author_name(creator or "")
    if first_n:
        etree.SubElement(au, f"{F}first-name").text = first_n
    if middle_n:
        etree.SubElement(au, f"{F}middle-name").text = middle_n
    if last_n or not (first_n or middle_n):
        etree.SubElement(au, f"{F}last-name").text = last_n

    etree.SubElement(ti, f"{F}book-title").text = title or fallback_title

    if description:
        ann = etree.SubElement(ti, f"{F}annotation")
        etree.SubElement(ann, f"{F}p").text = description[:2000]

    cover_id = ""
    if cover_bytes and cover_info:
        mime, ext = cover_info
        cover_id = f"cover.{ext}"
        cp = etree.SubElement(ti, f"{F}coverpage")
        im_el = etree.SubElement(cp, f"{F}image")
        im_el.set(L_HREF, f"#{cover_id}")

    if lang:
        etree.SubElement(ti, f"{F}lang").text = lang

    body_el = etree.SubElement(fb2, f"{F}body")
    for sec in sections:
        body_el.append(sec)

    normalize_fb2_sections(fb2)

    if cover_bytes and cover_info and cover_id:
        mime, _ext = cover_info
        b64_raw = base64.b64encode(cover_bytes).decode("ascii")
        b64_wrapped = "\n" + "\n".join(textwrap.wrap(b64_raw, 76)) + "\n"
        bin_el = etree.SubElement(fb2, f"{F}binary", id=cover_id)
        bin_el.set("content-type", mime)
        bin_el.text = b64_wrapped

    return etree.tostring(etree.ElementTree(fb2), encoding="unicode", pretty_print=True)


def convert_to_fb2_v2(raw: bytes, filename: str) -> str:
    """Конвертер Studio v2: для EPUB использует _epub_to_fb2_v2, иначе core.convert_to_fb2."""
    if Path(filename).suffix.lower() == ".epub":
        return _epub_to_fb2_v2(raw, fallback_title=Path(filename).stem)
    return core.convert_to_fb2(raw, filename)


def load_file_as_fb2_xml_v2(path: Path) -> tuple[str, str]:
    """Читает любой поддерживаемый файл для Studio v2 (XML UTF-8, кодировка)."""
    p = Path(path)
    raw = p.read_bytes()
    if p.suffix.lower() in FB2_EXTS:
        enc = core.FB2RepairEngine.detect_encoding(raw)
        body_xml = core._normalize_fb2_raw(raw)
    else:
        enc = "(импорт)"
        body_xml = convert_to_fb2_v2(raw, p.name)
    if not body_xml.lstrip().startswith("<?xml"):
        body_xml = '<?xml version="1.0" encoding="utf-8"?>\n' + body_xml
    return body_xml, enc


# ---------------------------------------------------------------------------
# Типографика, редактируемые абзацы, пословный дифф и сравнение До / После
# ---------------------------------------------------------------------------

_HYPHEN_KEEP_PREFIXES = {"по", "из", "во", "кое", "пол", "экс", "вице", "мини", "топ", "веб"}
_PROTECTED_ANCESTORS = {"poem", "stanza", "v", "table", "binary", "subtitle", "code"}
_NON_EDITABLE_P_ANCESTORS = {"title", "description"} | _PROTECTED_ANCESTORS
_PROOFREAD_SKIP_ANCESTORS = {
    "title", "description", "annotation", "epigraph", "cite", "note",
} | _PROTECTED_ANCESTORS
_TYPOGRAPHY_SKIP_ANCESTORS = {"epigraph", "cite", "note"} | _PROTECTED_ANCESTORS


def _is_protected_paragraph(p) -> bool:
    """True для абзацев внутри стихов, таблиц и прочих защищённых структур."""
    return any(_local_name(a.tag) in _PROTECTED_ANCESTORS for a in p.iterancestors())
_TOKEN_RE = re.compile(r"[А-Яа-яЁёA-Za-z0-9]+(?:-[А-Яа-яЁёA-Za-z0-9]+)*[,.;:!?…»)\"”]*|[^\w\s]+|\s+")

# Регулярные выражения для быстрого умного предфильтра корректуры
_PR_TYPO_RE = re.compile(
    r"(?:\b(?:чтото|ктото|гдето|както|кудато|откудато|всетаки|всётаки|потомучто|"
    r"незнаю|немогу|нехочу|небыло|изза|изпод|врядли|вообщем)\b|"
    r"\b[А-Яа-яЁё]{3,}(?:тца|цца)\b|"
    r"\b([А-Яа-яЁё]{2,})\s+\1\b|"
    r"[А-Яа-яЁё]+[A-Za-z]|[A-Za-z]+[А-Яа-яЁё]|"
    r",,|\?\.)",
    re.IGNORECASE,
)
_PR_LOWER_AFTER_END_RE = re.compile(r"(?<![А-Яа-яЁё])[А-Яа-яЁё]{3,}[.?!]\s+[а-яё]{2,}")
_PR_DOUBLE_DOT_RE = re.compile(r"(?:^|[^.])\.\.(?:[^.]|$)")
_PR_INTRO_START_RE = re.compile(
    r"(?:^|[.;:!?—–«»(\"]\s+)"
    r"(?:кажется|конечно|возможно|наверное|вероятно|видимо|очевидно|пожалуй|кстати|"
    r"впрочем|значит|итак|по-моему|по-видимому|может\s+быть|должно\s+быть|к\s+счастью|к\s+сожалению)"
    r"\s+(?=[А-Яа-яЁё])",
    re.IGNORECASE,
)
_PR_INTRO_MID_RE = re.compile(
    r"[а-яё]{2,}\s+"
    r"(?:конечно|наверное|вероятно|кстати|впрочем|пожалуй|по-моему|по-видимому|к\s+счастью|к\s+сожалению)"
    r"\s+(?=[А-Яа-яЁё])",
    re.IGNORECASE,
)
_PR_VOCATIVE_RE = re.compile(
    r"(?:[А-Яа-яЁё]{2,}\s+(?:дружище|приятель|браток|старик|сынок|ребята|господа|"
    r"коллега|товарищ|командир|капитан|доктор|профессор)\b|"
    r"[а-яё]{2,}\s+[А-ЯЁ][а-яё]{2,}[!?])"
)
_PR_CONJ_RE = re.compile(
    r"\b(?:а|но|зато|что|чтобы|котор[а-яё]+|потому\s+что|так\s+как|хотя|если|когда|пока|"
    r"будто|словно|стоящ[а-яё]+|сидящ[а-яё]+|лежащ[а-яё]+|идущ[а-яё]+|смотрящ[а-яё]+|"
    r"глядя|увидев|услышав|подумав|сказав)\b"
)
_PR_PRECEDING_COMMA_PREP_RE = re.compile(
    r"(?:^|[,;:.!?—–«»(\"])\s*(?:в|во|на|за|по|под|над|при|про|для|без|до|от|из|из-за|"
    r"о|об|обо|к|ко|с|со|у|между|через|перед|после|ради|несмотря\s+на|и|даже)?$",
    re.IGNORECASE,
)
_PR_CLAUSE_SPLIT_RE = re.compile(r"[,.;:!?—–()«»\"]+")


def _has_unpunctuated_conjunction(s: str) -> bool:
    for m in _PR_CONJ_RE.finditer(s):
        left_r = s[:m.start()].rstrip()
        if not left_r:
            continue
        if left_r[-1] in ",;:.!?—–«»(\"-":
            continue
        if _PR_PRECEDING_COMMA_PREP_RE.search(left_r):
            continue
        return True
    return False


def is_suspicious_paragraph_for_proofread(
    text: str,
    *,
    rare_oov_words: set[str] | None = None,
) -> bool:
    """Быстрый локальный предфильтр: определяет, стоит ли отдавать абзац в ИИ-корректуру."""
    s = " ".join(str(text or "").split()).strip()
    if len(s) < 8:
        return False
    if (
        _PR_TYPO_RE.search(s)
        or _PR_LOWER_AFTER_END_RE.search(s)
        or _PR_DOUBLE_DOT_RE.search(s)
        or _PR_INTRO_START_RE.search(s)
        or _PR_INTRO_MID_RE.search(s)
        or _PR_VOCATIVE_RE.search(s)
        or _has_unpunctuated_conjunction(s)
    ):
        return True
    if rare_oov_words:
        for tok in pg._CYR_LOWER_TOKEN_RE.findall(s):
            if tok in rare_oov_words:
                return True
    for clause in _PR_CLAUSE_SPLIT_RE.split(s):
        if len(clause.split()) >= 16:
            return True
    return False


def apply_compact_replacements(old_text: str, replacements: list) -> str:
    """Безопасно применяет точечные патчи [[было, стало], ...] к исходному абзацу."""
    cur = str(old_text or "")
    if not isinstance(replacements, list):
        return cur
    for pair in replacements:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        src = str(pair[0] or "").strip("\r\n")
        dst = str(pair[1] or "").strip("\r\n")
        if len(src.strip()) < 2 or not dst.strip() or src == dst:
            continue
        ratio = len(dst) / max(len(src), 1)
        if not (0.50 <= ratio <= 1.75):
            continue
        if difflib.SequenceMatcher(None, src.lower(), dst.lower()).ratio() < 0.50:
            continue
        if cur.count(src) == 1:
            cur = cur.replace(src, dst, 1)
    return " ".join(cur.split()).strip()


def get_section_title(el: etree._Element | None) -> str:
    """Возвращает заголовок ближайшей секции для группировки правок."""
    if el is None:
        return "Общее"
    for anc in el.iterancestors():
        ln = _local_name(anc.tag)
        if ln == "section":
            for ch in anc:
                if _local_name(ch.tag) == "title":
                    txt = " ".join("".join(ch.itertext()).split()).strip()
                    if txt:
                        return txt[:80]
        elif ln == "description":
            return "Метаданные"
        elif ln == "body":
            b_name = (anc.get("name") or "").strip().lower()
            if b_name == "notes":
                return "Примечания"
            return "Вступление"
    return "Общее"


def build_paragraph_context_map(root: etree._Element | None) -> dict[etree._Element, dict]:
    """Строит карту p_idx, заголовка главы и соседних строк для каждого редактируемого <p>."""
    if root is None:
        return {}
    paras = iter_editable_paragraphs(root)
    chapters = [get_section_title(p) for p in paras]
    texts = [" ".join("".join(p.itertext()).split()).strip() for p in paras]
    total = len(paras)
    ctx_map: dict[etree._Element, dict] = {}
    for idx, p in enumerate(paras):
        ch = chapters[idx]
        prev_txt = texts[idx - 1][:140] if idx > 0 and chapters[idx - 1] == ch else ""
        next_txt = texts[idx + 1][:140] if idx + 1 < total and chapters[idx + 1] == ch else ""
        ctx_map[p] = {
            "p_idx": idx,
            "chapter": ch,
            "context_before": prev_txt,
            "context_after": next_txt,
        }
    return ctx_map


def fix_typography_text(text: str) -> str:
    """Безопасная детерминированная очистка типографики и пробелов в тексте."""
    if not text:
        return ""
    s = str(text).replace("\u00ad", "")

    # 1. Склейка слоговых переносов через \n (с сохранением приставок по-/из-/...)
    def _join_hyphen(m: re.Match) -> str:
        left, right = m.group(1), m.group(2)
        if left.lower() in _HYPHEN_KEEP_PREFIXES:
            return f"{left}-{right}"
        return f"{left}{right}"

    s = re.sub(r"([А-Яа-яЁёA-Za-z]{2,})-\s*\n\s*([а-яёa-z]{2,})", _join_hyphen, s)

    # 2. Нормализация неразрывных/тонких пробелов, табуляции и переносов строк
    s = re.sub(r"[\u00a0\u2009\t\r\n]+", " ", s)
    s = re.sub(r" {2,}", " ", s).strip()
    if not s:
        return ""

    # 3. Балансные прямые кавычки "..." -> «...» (только при кириллице и без XML/кода)
    if '"' in s and s.count('"') % 2 == 0 and re.search(r"[А-Яа-яЁё]", s):
        if not any(ch in s for ch in ("<", ">", "=")):
            s = re.sub(r'"([^"]+)"', r"«\1»", s)

    # 4. Убираем пробелы перед знаками препинания и сразу после открывающих кавычек/скобок
    s = re.sub(r"\s+([,.;:!?»)])", r"\1", s)
    s = re.sub(r"([«(])\s+", r"\1", s)

    # 5. Восстанавливаем пробел после [,;!?] перед буквой/« (числа 3,14 и URL/точки не трогаем)
    s = re.sub(r"([,;!?])([А-Яа-яЁёA-Za-z«])", r"\1 \2", s)
    s = re.sub(r"([А-Яа-яЁё]):([А-Яа-яЁё])", r"\1: \2", s)

    # 6. Длинное тире в начале диалогов и между словами
    s = re.sub(r"^[-–]\s+", "— ", s)
    s = re.sub(r"(?<=\S)\s+-\s+(?=\S)", " — ", s)
    return re.sub(r" {2,}", " ", s).strip()


def iter_editable_paragraphs(root: etree._Element | None) -> list[etree._Element]:
    """Возвращает чистые текстовые <p> внутри <body> (без title/description/code и вложенных тегов)."""
    if root is None:
        return []
    out: list[etree._Element] = []
    bodies = [el for el in root if _local_name(el.tag) == "body"]
    if not bodies:
        bodies = [el for el in root.iter() if _local_name(el.tag) == "body"]
    for body in bodies:
        for p in body.iter(f"{F}p"):
            if list(p):
                continue
            if any(_local_name(a.tag) in _NON_EDITABLE_P_ANCESTORS for a in p.iterancestors()):
                continue
            out.append(p)
    return out


def render_inline_word_diff(old_text: str, new_text: str) -> tuple[str, str]:
    """Строит безопасный экранированный HTML с пословной подсветкой <mark class='w-del'/'w-ins'>."""
    old_toks = _TOKEN_RE.findall(old_text or "")
    new_toks = _TOKEN_RE.findall(new_text or "")
    sm = difflib.SequenceMatcher(None, old_toks, new_toks, autojunk=False)
    b_parts: list[str] = []
    a_parts: list[str] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        old_seg = html.escape("".join(old_toks[i1:i2]))
        new_seg = html.escape("".join(new_toks[j1:j2]))
        if tag == "equal":
            b_parts.append(old_seg)
            a_parts.append(new_seg)
        elif tag == "replace":
            if old_seg:
                b_parts.append(f'<mark class="w-del">{old_seg}</mark>')
            if new_seg:
                a_parts.append(f'<mark class="w-ins">{new_seg}</mark>')
        elif tag == "delete" and old_seg:
            b_parts.append(f'<mark class="w-del">{old_seg}</mark>')
        elif tag == "insert" and new_seg:
            a_parts.append(f'<mark class="w-ins">{new_seg}</mark>')
    return "".join(b_parts), "".join(a_parts)


# ---------------------------------------------------------------------------
# Расширенный движок (добавляет timeout, batch_size и карточки Было → Стало)
# ---------------------------------------------------------------------------

class _LLMRunawayError(ValueError):
    """Внутреннее исключение при зацикливании или превышении лимита генерации ответа ИИ."""


class _LLMLengthTruncatedError(ValueError):
    """Внутреннее исключение при обрыве ответа по max_tokens (finish_reason == 'length')."""


def _has_repetition_loop(text: str) -> bool:
    """True, если хвост генерации зациклился на повторяющихся фрагментах или пустом шуме."""
    if not text:
        return False
    n = len(text)
    if n >= 200 and not text[-180:].strip():
        return True
    if n >= 240:
        tail_win = text[-720:]
        anchor = tail_win[-24:]
        if len(anchor.strip()) >= 12:
            wlen = len(tail_win)
            pos2 = wlen - 24
            search_end = pos2
            while search_end > 0:
                pos1 = tail_win.rfind(anchor, 0, search_end)
                if pos1 < 0:
                    break
                period = pos2 - pos1
                if period > 240:
                    break
                if period >= 24 and wlen >= period * 3:
                    unit = tail_win[-period:]
                    if unit.strip() and tail_win[-period * 3:] == unit * 3:
                        return True
                search_end = pos1
    if n >= 320:
        tail_win = text[-640:]
        lines = [ln.strip() for ln in tail_win.splitlines() if len(ln.strip()) >= 24]
        if len(lines) >= 4:
            from collections import Counter as _LoopCounter
            _, cnt = _LoopCounter(lines).most_common(1)[0]
            if cnt >= 4:
                return True
    return False


_NETWORK_RETRY_DELAYS = (2.0, 5.0, 15.0)
_TRANSIENT_HTTP_STATUSES = {429, 500, 502, 503}


def _http_status_code(exc: BaseException) -> int | None:
    for obj in (
        exc,
        getattr(exc, "response", None),
        getattr(exc, "request", None),
        getattr(getattr(exc, "response", None), "request", None),
    ):
        if obj is None:
            continue
        for attr in ("status_code", "status", "code"):
            try:
                value = getattr(obj, attr, None)
            except Exception:
                continue
            if isinstance(value, int) and 100 <= value <= 599:
                return value
    return None


def _header_value(headers, name: str) -> str | None:
    if headers is None:
        return None
    try:
        value = headers.get(name)  # type: ignore[attr-defined]
        if value is not None:
            return str(value)
    except Exception:
        pass
    try:
        items = headers.items()  # type: ignore[attr-defined]
    except Exception:
        return None
    try:
        for key, value in items:
            if str(key).lower() == name.lower():
                return str(value)
    except Exception:
        return None
    return None


def retry_after_seconds(exc: BaseException, *, now: datetime | None = None) -> float | None:
    """Извлекает Retry-After (секунды или HTTP-date) из исключения либо его ответа."""
    headers = None
    for obj in (exc, getattr(exc, "response", None), getattr(exc, "request", None)):
        if obj is None:
            continue
        headers = getattr(obj, "headers", None)
        value = _header_value(headers, "Retry-After")
        if value:
            break
    else:
        value = None
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except Exception:
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return max(0.0, (parsed - current).total_seconds())


def is_transient_network_error(exc: BaseException) -> bool:
    """Временные сетевые/серверные ошибки, которые безопасно повторять."""
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    if _http_status_code(exc) in _TRANSIENT_HTTP_STATUSES:
        return True
    type_name = type(exc).__name__.lower()
    module_name = type(exc).__module__.lower()
    markers = (
        "timeout", "timedout", "connecterror", "connectionerror", "networkerror",
        "readerror", "writeerror", "remoteprotocolerror", "servererror", "apiconnectionerror",
        "ratelimit", "rate_limit", "toomanyrequests",
    )
    return any(marker in type_name or marker in module_name for marker in markers)


def network_retry_delay(exc: BaseException, attempt_index: int) -> float:
    """Пауза перед повтором: Retry-After провайдера либо 2с -> 5с -> 15с."""
    retry_after = retry_after_seconds(exc)
    if retry_after is not None:
        return min(retry_after, 600.0)
    idx = max(0, min(int(attempt_index or 0), len(_NETWORK_RETRY_DELAYS) - 1))
    return float(_NETWORK_RETRY_DELAYS[idx])


class FB2RepairEngineV2(core.FB2RepairEngine):
    """Надстройка над FB2RepairEngine: no-think, json_schema, устойчивый парсинг и учёт токенов/стоимости."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._no_think_supported: bool = True
        self._no_think_mode: str = "both"  # id текущего профиля рассуждений (или legacy none)
        self._json_schema_supported: bool = True
        self._stream_usage_supported: bool = True
        self._active_base_url: str = ""
        self._active_provider_id: str = ""
        self._usage_lock = threading.Lock()
        self._active_pricing: dict = aip.resolve_model_pricing("local", "", base_url="")
        self._usage_totals: dict = self._empty_usage_totals(self._active_pricing)

    @staticmethod
    def _empty_usage_totals(pricing: dict | None = None, *, model: str = "", provider_id: str = "") -> dict:
        pr = pricing if isinstance(pricing, dict) else aip.resolve_model_pricing("local", "", base_url="")
        is_loc = bool(pr.get("is_local"))
        return {
            "provider_id": provider_id or ("local" if is_loc else "custom"),
            "model": model,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cached_tokens": 0,
            "reasoning_tokens": 0,
            "total_tokens": 0,
            "requests": 0,
            "estimated": False,
            "is_local": is_loc,
            "input_per_1m": pr.get("input_per_1m"),
            "output_per_1m": pr.get("output_per_1m"),
            "price_source": pr.get("price_source", "unknown"),
            "cost_usd": 0.0 if is_loc else (0.0 if (pr.get("input_per_1m") is not None and pr.get("output_per_1m") is not None) else None),
        }

    def reset_usage_tracking(self, pricing: dict | None = None, *, model: str = "", provider_id: str = "") -> None:
        pr = pricing if isinstance(pricing, dict) else aip.resolve_model_pricing(provider_id, model)
        with self._usage_lock:
            self._active_pricing = dict(pr)
            self._usage_totals = self._empty_usage_totals(pr, model=model, provider_id=provider_id)

    def get_usage_snapshot(self) -> dict:
        with self._usage_lock:
            return dict(self._usage_totals)

    def _merge_usage_snapshot(self, saved: dict | None) -> None:
        """Добавляет уже оплаченные токены из чекпоинта к текущему учёту запуска."""
        if not isinstance(saved, dict):
            return
        with self._usage_lock:
            totals = self._usage_totals
            for key in ("prompt_tokens", "completion_tokens", "cached_tokens", "reasoning_tokens", "requests"):
                try:
                    totals[key] = int(totals.get(key) or 0) + max(0, int(saved.get(key) or 0))
                except (TypeError, ValueError):
                    continue
            totals["total_tokens"] = int(totals.get("prompt_tokens") or 0) + int(totals.get("completion_tokens") or 0)
            if saved.get("estimated"):
                totals["estimated"] = True
            totals["cost_usd"] = aip.calculate_cost_usd(
                totals["prompt_tokens"],
                totals["completion_tokens"],
                self._active_pricing,
                cached_tokens=int(totals.get("cached_tokens") or 0),
            )
            snap = dict(totals)
        self._emit_event({"type": "usage", **snap})

    def _wait_network_retry(self, delay_sec: float) -> None:
        """Прерываемо ждёт между сетевыми повторами через stop_event движка."""
        deadline = time.monotonic() + max(0.0, float(delay_sec or 0.0))
        stop_event = getattr(self, "stop_event", None) or getattr(self, "_stop_event", None)
        while True:
            self._check_stop()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            if stop_event is not None and hasattr(stop_event, "wait"):
                if stop_event.wait(min(0.05, remaining)):
                    self._check_stop()
            else:
                time.sleep(min(0.05, remaining))

    @staticmethod
    def _extract_usage_counts(usage_obj) -> tuple[int, int, int, int]:
        if usage_obj is None:
            return 0, 0, 0, 0
        if isinstance(usage_obj, dict):
            pt = int(usage_obj.get("prompt_tokens") or 0)
            ct = int(usage_obj.get("completion_tokens") or 0)
            det = usage_obj.get("prompt_tokens_details") or {}
            cached = int((det.get("cached_tokens") if isinstance(det, dict) else 0) or usage_obj.get("cached_tokens") or 0)
            cdet = usage_obj.get("completion_tokens_details") or {}
            reasoning = int(
                (cdet.get("reasoning_tokens") if isinstance(cdet, dict) else 0)
                or usage_obj.get("reasoning_tokens")
                or 0
            )
            return pt, ct, cached, reasoning
        pt = int(getattr(usage_obj, "prompt_tokens", 0) or 0)
        ct = int(getattr(usage_obj, "completion_tokens", 0) or 0)
        det = getattr(usage_obj, "prompt_tokens_details", None)
        if isinstance(det, dict):
            cached = int(det.get("cached_tokens") or 0)
        elif det is not None:
            cached = int(getattr(det, "cached_tokens", 0) or 0)
        else:
            cached = int(getattr(usage_obj, "cached_tokens", 0) or 0)
        cdet = getattr(usage_obj, "completion_tokens_details", None)
        if isinstance(cdet, dict):
            reasoning = int(cdet.get("reasoning_tokens") or 0)
        elif cdet is not None:
            reasoning = int(getattr(cdet, "reasoning_tokens", 0) or 0)
        else:
            reasoning = int(getattr(usage_obj, "reasoning_tokens", 0) or 0)
        return pt, ct, cached, reasoning

    def _record_usage(
        self,
        prompt_tokens: int,
        completion_tokens: int,
        cached_tokens: int = 0,
        reasoning_tokens: int = 0,
        *,
        estimated: bool = False,
        stage_label: str = "",
    ) -> None:
        r_tok = max(0, int(reasoning_tokens or 0))
        with self._usage_lock:
            u = self._usage_totals
            u["requests"] = int(u.get("requests", 0)) + 1
            u["prompt_tokens"] = int(u.get("prompt_tokens", 0)) + max(0, int(prompt_tokens or 0))
            u["completion_tokens"] = int(u.get("completion_tokens", 0)) + max(0, int(completion_tokens or 0))
            u["cached_tokens"] = int(u.get("cached_tokens", 0)) + max(0, int(cached_tokens or 0))
            u["reasoning_tokens"] = int(u.get("reasoning_tokens", 0)) + r_tok
            u["total_tokens"] = u["prompt_tokens"] + u["completion_tokens"]
            if estimated:
                u["estimated"] = True
            u["cost_usd"] = aip.calculate_cost_usd(
                u["prompt_tokens"],
                u["completion_tokens"],
                self._active_pricing,
                cached_tokens=u["cached_tokens"],
            )
            snap = dict(u)
        self._emit_event({"type": "usage", **snap})
        if r_tok > 0:
            prefix = f"[{stage_label}] " if stage_label else ""
            self.info(
                f"{prefix}Токены рассуждений: {r_tok}",
                detail=f"Всего токенов рассуждений по книге: {snap['reasoning_tokens']}",
            )

    def _log(self, level: str, msg: str, detail: str = ""):
        human_msg, tech_detail = pg.humanize_log_message(level, msg, detail)
        human_msg = diagnostics.mask_secrets(human_msg)
        tech_detail = diagnostics.mask_secrets(tech_detail)
        try:
            getattr(core.log, level, core.log.info)(human_msg)
        except Exception:
            pass
        try:
            self._on_log(f"[{level.upper()}] {human_msg}")
        except Exception:
            pass
        self._emit_event({
            "type": "log_entry",
            "level": "warning" if level == "warning" else ("error" if level == "error" else "info"),
            "text": human_msg,
            "detail": tech_detail,
        })

    def info(self, msg, detail: str = ""):
        self._log("info", msg, detail=detail)

    def warn(self, msg, detail: str = ""):
        self._log("warning", msg, detail=detail)

    def error(self, msg, detail: str = ""):
        self._log("error", msg, detail=detail)

    def make_client(self, base_url: str, api_key: str = "", timeout: float = 120.0, provider_id: str = ""):
        pid = str(provider_id or "").strip().lower() or aip.infer_provider_from_url(base_url)
        url = aip.normalize_provider_url(pid, base_url)
        key = (api_key or "").strip() or "not-needed"
        headers = aip.extra_headers_for_provider(pid, url)
        kwargs = {"base_url": url, "api_key": key, "timeout": timeout, "max_retries": 0}
        if headers:
            kwargs["default_headers"] = headers
        self._active_base_url = url
        self._active_provider_id = pid
        return core.OpenAI(**kwargs)

    def _ask_llm(
        self,
        client,
        model: str,
        system: str,
        user: str,
        stage_label: str = "",
        *,
        no_think: bool = False,
        json_schema: dict | None = None,
        temperature: float = 0.1,
        max_attempts: int = 3,
        max_tokens: int | None = None,
        detect_loops: bool = True,
        wall_timeout: float | None = None,
    ) -> dict | None:
        """Запрос к модели со стримингом, адаптивным reasoning-профилем, json_schema и защитой от обрезания."""
        client_url_raw = str(getattr(client, "base_url", "") or "").strip()
        active_url = str(getattr(self, "_active_base_url", "") or "").strip()
        eff_base_url = client_url_raw or active_url
        if client_url_raw and active_url and client_url_raw.rstrip("/").lower() != active_url.rstrip("/").lower():
            eff_pid = aip.infer_provider_from_url(client_url_raw)
        else:
            eff_pid = str(getattr(self, "_active_provider_id", "") or "").strip() or aip.infer_provider_from_url(eff_base_url)

        chain = aip.build_reasoning_fallback_chain(
            eff_base_url, model, fast_no_think=bool(no_think), provider_id=eff_pid
        )
        if not getattr(self, "_no_think_supported", True) and no_think:
            prof_idx = len(chain) - 1
        else:
            cached_idx = aip.get_cached_reasoning_profile_idx(eff_base_url, model, bool(no_think))
            prof_idx = min(max(0, cached_idx), len(chain) - 1)

        if not no_think:
            base_mt = int(max_tokens) if (max_tokens is not None and int(max_tokens) > 0) else 2048
            cur_max_tokens: int | None = max(2048, min(4096, base_mt))
        else:
            base_mt = int(max_tokens) if (max_tokens is not None and int(max_tokens) > 0) else 0
            cached_mt = int(aip.get_cached_forced_max_tokens(eff_base_url, model) or 0)
            combined_mt = max(base_mt, cached_mt)
            cur_max_tokens = combined_mt if combined_mt > 0 else None

        use_schema = bool(json_schema is not None and getattr(self, "_json_schema_supported", True))
        schema_kwargs = (
            {
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "fb2_studio_response", "strict": True, "schema": json_schema},
                }
            }
            if use_schema
            else {}
        )

        def _build_messages_for_profile(prof: dict) -> list[dict]:
            sys_txt = str(system or "")
            suf = str(prof.get("append_system_suffix") or "").strip()
            if suf and not sys_txt.rstrip().endswith(suf):
                sys_txt = f"{sys_txt.rstrip()}\n{suf}" if sys_txt.strip() else suf
            return [
                {"role": "system", "content": sys_txt},
                {"role": "user", "content": user},
            ]

        def _create_with_fallback(stream_flag: bool, cur_temp: float):
            nonlocal prof_idx, schema_kwargs
            network_retries = 0
            max_tries = max(len(chain) + 4 + len(_NETWORK_RETRY_DELAYS), 8)
            for _ in range(max_tries):
                prof = chain[min(prof_idx, len(chain) - 1)]
                call_kw = {
                    "model": model,
                    "temperature": float(cur_temp),
                    "messages": _build_messages_for_profile(prof),
                }
                if stream_flag:
                    call_kw["stream"] = True
                    if getattr(self, "_stream_usage_supported", True):
                        call_kw["stream_options"] = {"include_usage": True}
                if cur_max_tokens is not None and int(cur_max_tokens) > 0:
                    call_kw["max_tokens"] = int(cur_max_tokens)
                prof_kw = prof.get("call_kwargs")
                if isinstance(prof_kw, dict) and prof_kw:
                    for k_p, v_p in prof_kw.items():
                        call_kw[k_p] = copy.deepcopy(v_p)
                if schema_kwargs:
                    call_kw.update(schema_kwargs)
                try:
                    resp_obj = client.chat.completions.create(**call_kw)
                    aip.set_cached_reasoning_profile_idx(eff_base_url, model, bool(no_think), prof_idx)
                    self._no_think_mode = prof.get("id", "none")
                    return resp_obj
                except Exception as exc:
                    kind, msg = core.classify_api_error(exc)
                    if kind == "auth":
                        raise core.AuthFailed(msg) from exc
                    if is_transient_network_error(exc):
                        if network_retries >= len(_NETWORK_RETRY_DELAYS):
                            raise core.ServerUnavailable(str(exc)) from exc
                        delay_sec = network_retry_delay(exc, network_retries)
                        status_code = _http_status_code(exc)
                        network_retries += 1
                        self._emit_event({
                            "type": "ai_phase",
                            "phase": "retry",
                            "stage": stage_label,
                            "attempt": network_retries,
                            "max_attempts": len(_NETWORK_RETRY_DELAYS) + 1,
                            "detail": (
                                f"Временная ошибка сети"
                                + (f" (HTTP {status_code})" if status_code else "")
                                + f" — повтор через {delay_sec:g} с…"
                            ),
                        })
                        self.warn(
                            "Временный сбой связи с ИИ — повторяю запрос",
                            detail=f"{stage_label}: {type(exc).__name__}, HTTP {status_code or '-'}, пауза {delay_sec:g} с",
                        )
                        self._wait_network_retry(delay_sec)
                        continue
                    if kind == "connection":
                        raise core.ServerUnavailable(str(exc)) from exc
                    err_l = str(exc).lower()
                    status_code = getattr(exc, "status_code", None) or getattr(
                        getattr(exc, "response", None), "status_code", None
                    )
                    is_bad_req = (
                        status_code in (400, 422)
                        or isinstance(exc, TypeError)
                        or any(
                            tok in err_l
                            for tok in (
                                "400", "422", "bad request", "unrecognized",
                                "unknown", "unexpected", "unsupported", "invalid", "not permitted",
                            )
                        )
                    )
                    mentions_schema = any(
                        tok in err_l for tok in ("response_format", "json_schema", "structured")
                    )
                    mentions_reasoning = any(
                        tok in err_l
                        for tok in (
                            "reasoning", "reasoning_effort", "chat_template_kwargs",
                            "enable_thinking", "thinking_config", "thinking_budget",
                            "exclude", "effort", "extra_body", "thinking",
                        )
                    )
                    dropped = False
                    if (
                        stream_flag
                        and getattr(self, "_stream_usage_supported", True)
                        and (
                            (isinstance(exc, TypeError) and "stream_options" in err_l)
                            or any(tok in err_l for tok in ("stream_options", "include_usage"))
                            or ("extra inputs are not permitted" in err_l and prof_idx >= (len(chain) - 1))
                        )
                    ):
                        self._stream_usage_supported = False
                        dropped = True
                    if (
                        not dropped
                        and schema_kwargs
                        and (
                            (isinstance(exc, TypeError) and ("response_format" in err_l or not mentions_reasoning))
                            or (mentions_schema and not mentions_reasoning)
                        )
                    ):
                        self._json_schema_supported = False
                        schema_kwargs = {}
                        dropped = True
                    if (
                        not dropped
                        and prof_idx < (len(chain) - 1)
                        and (is_bad_req or mentions_reasoning)
                    ):
                        prev_id = prof.get("id", "")
                        prof_idx += 1
                        next_prof = chain[prof_idx]
                        next_id = next_prof.get("id", "")
                        aip.set_cached_reasoning_profile_idx(eff_base_url, model, bool(no_think), prof_idx)
                        self._no_think_mode = next_id
                        if next_id == "none" and no_think:
                            self._no_think_supported = False
                        self.warn(
                            f"Модель не приняла параметр рассуждений ({prev_id}) — пробую {next_id}",
                            detail=f"{stage_label}: {type(exc).__name__}: {exc}",
                        )
                        dropped = True
                    if (
                        not dropped
                        and schema_kwargs
                        and is_bad_req
                        and prof_idx >= (len(chain) - 1)
                    ):
                        self._json_schema_supported = False
                        schema_kwargs = {}
                        dropped = True
                    if dropped:
                        network_retries = 0
                        continue
                    raise
            raise RuntimeError("Не удалось выполнить запрос к ИИ")

        client_timeout = getattr(client, "timeout", 120.0)
        try:
            timeout_s = float(getattr(client_timeout, "read", client_timeout) or 120.0)
        except Exception:
            timeout_s = 120.0
        wall_limit = (
            float(wall_timeout)
            if wall_timeout is not None
            else (min(max(75.0, timeout_s), 180.0) if no_think else max(150.0, timeout_s * 1.5))
        )
        est_prompt_tokens = max(1, (len(system or "") + len(user or "")) // 4)

        attempts_n = max(1, int(max_attempts or 3))
        cur_temp = float(temperature)
        attempt_idx = 0
        trunc_boosts = 0
        transport_retries = 0
        while attempt_idx < attempts_n:
            attempt = attempt_idx + 1
            self._check_stop()
            hard_tok_limit = (
                (int(cur_max_tokens) + 160)
                if (cur_max_tokens is not None and int(cur_max_tokens) > 0)
                else None
            )
            resp = None
            try:
                t0 = time.perf_counter()
                t_first_tok: float | None = None
                chunks_n = 0
                usage_prompt = 0
                usage_tokens = 0
                usage_cached = 0
                usage_reasoning = 0
                content_parts: list[str] = []
                reason_parts: list[str] = []
                last_emit = 0.0
                thinking = False
                in_think_tag = False
                finish_reason = None

                self._emit_event({
                    "type": "ai_phase",
                    "phase": "prefill",
                    "stage": stage_label,
                    "attempt": attempt,
                    "max_attempts": attempts_n,
                    "detail": (
                        f"Повтор запроса в ИИ ({attempt}/{attempts_n})…"
                        if attempt > 1
                        else "Отправляю фрагмент в ИИ…"
                    ),
                })

                try:
                    resp = _create_with_fallback(True, cur_temp)
                except (core.StopRequested, core.AuthFailed, core.ServerUnavailable):
                    raise
                except Exception:
                    resp = _create_with_fallback(False, cur_temp)

                if hasattr(resp, "choices"):
                    content = ""
                    if getattr(resp, "choices", None):
                        ch_ns = resp.choices[0]
                        content = ch_ns.message.content or ""
                        finish_reason = getattr(ch_ns, "finish_reason", None)
                    u_p, u_c, u_cached, u_reason = self._extract_usage_counts(getattr(resp, "usage", None))
                    dt = max(time.perf_counter() - t0, 0.001)
                    tok_est = u_c or (max(1, len(content) // 4) if content else 0)
                    if tok_est:
                        self._emit_event({
                            "type": "stream",
                            "phase": "generating",
                            "tokens": tok_est,
                            "tok_per_sec": round(tok_est / dt, 1),
                            "elapsed": round(dt, 1),
                            "thinking": False,
                            "stage": stage_label,
                        })
                    self._record_usage(
                        u_p or est_prompt_tokens,
                        tok_est,
                        u_cached,
                        u_reason,
                        estimated=(u_p == 0 or u_c == 0),
                        stage_label=stage_label,
                    )
                    if finish_reason == "length" and (cur_max_tokens is None or int(cur_max_tokens) < 4096) and trunc_boosts < 2:
                        raise _LLMLengthTruncatedError("Ответ модели обрезан по лимиту длины (finish_reason=length)")
                    try:
                        return pg.repair_and_parse_json(content)
                    except (json.JSONDecodeError, ValueError) as exc_p:
                        if finish_reason == "length":
                            raise _LLMLengthTruncatedError("Ответ модели обрезан по лимиту длины") from exc_p
                        raise

                for chunk in resp:
                    self._check_stop()
                    u_obj = getattr(chunk, "usage", None)
                    if u_obj is None and isinstance(chunk, dict):
                        u_obj = chunk.get("usage")
                    if u_obj is not None:
                        u_p, u_c, u_cached, u_reason = self._extract_usage_counts(u_obj)
                        if u_p > 0:
                            usage_prompt = u_p
                        if u_c > 0:
                            usage_tokens = u_c
                        if u_cached > 0:
                            usage_cached = u_cached
                        if u_reason > 0:
                            usage_reasoning = u_reason

                    choices = getattr(chunk, "choices", None)
                    if choices is None and isinstance(chunk, dict):
                        choices = chunk.get("choices")
                    if not choices:
                        continue
                    ch0 = choices[0]
                    fr = ch0.get("finish_reason") if isinstance(ch0, dict) else getattr(ch0, "finish_reason", None)
                    if fr:
                        finish_reason = fr
                    delta = getattr(ch0, "delta", None)
                    if delta is None and isinstance(ch0, dict):
                        delta = ch0.get("delta")
                    if delta is None:
                        continue

                    if isinstance(delta, dict):
                        rc = delta.get("reasoning_content") or delta.get("reasoning")
                        cc = delta.get("content")
                    else:
                        rc = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
                        cc = getattr(delta, "content", None)
                    if rc:
                        if t_first_tok is None:
                            t_first_tok = time.perf_counter()
                        chunks_n += 1
                        reason_parts.append(str(rc))
                        thinking = True
                    if cc:
                        if t_first_tok is None:
                            t_first_tok = time.perf_counter()
                        chunks_n += 1
                        content_parts.append(cc)
                        c_low = cc.lower()
                        if any(tag in c_low for tag in ("<think>", "<|thought|>", "<thought>")):
                            in_think_tag = True
                        if any(tag in c_low for tag in ("</think>", "</|thought|>", "</thought>", "<|end_of_thought|>")):
                            in_think_tag = False
                        thinking = in_think_tag

                    now = time.perf_counter()
                    toks_cur = usage_tokens or chunks_n
                    if hard_tok_limit is not None and toks_cur > hard_tok_limit:
                        if (thinking or reason_parts) and (cur_max_tokens is None or int(cur_max_tokens) < 4096):
                            raise _LLMLengthTruncatedError(
                                f"Модель ушла в рассуждения и превысила лимит токенов ({toks_cur})"
                            )
                        raise _LLMRunawayError(f"Превышен лимит токенов ответа ({toks_cur})")
                    if (now - t0) > wall_limit:
                        raise _LLMRunawayError(f"Превышено время ответа потока ({int(now - t0)} с)")
                    if detect_loops and chunks_n >= 16 and chunks_n % 12 == 0:
                        if _has_repetition_loop("".join(content_parts[-72:])) or (
                            reason_parts and _has_repetition_loop("".join(reason_parts[-72:]))
                        ):
                            raise _LLMRunawayError("Обнаружено зацикливание генерации")

                    if chunks_n and (now - last_emit) >= 0.15:
                        last_emit = now
                        dt = max(now - t0, 0.001)
                        gen_dt = (
                            max(now - t_first_tok, 0.05)
                            if (t_first_tok is not None and chunks_n >= 2)
                            else max(dt, 0.05)
                        )
                        self._emit_event({
                            "type": "stream",
                            "phase": "thinking" if thinking else "generating",
                            "tokens": toks_cur,
                            "tok_per_sec": round(toks_cur / gen_dt, 1),
                            "elapsed": round(dt, 1),
                            "thinking": thinking,
                            "stage": stage_label,
                        })

                full_content = "".join(content_parts)
                now = time.perf_counter()
                dt = max(now - t0, 0.001)
                gen_dt = (
                    max(now - t_first_tok, 0.05)
                    if (t_first_tok is not None and chunks_n >= 2)
                    else max(dt, 0.05)
                )
                toks = usage_tokens or chunks_n or (max(1, len(full_content) // 4) if full_content else 0)
                if toks:
                    self._emit_event({
                        "type": "stream",
                        "phase": "generating",
                        "tokens": toks,
                        "tok_per_sec": round(toks / gen_dt, 1),
                        "elapsed": round(dt, 1),
                        "thinking": False,
                        "stage": stage_label,
                    })
                self._record_usage(
                    usage_prompt or est_prompt_tokens,
                    toks,
                    usage_cached,
                    usage_reasoning,
                    estimated=(usage_prompt == 0 or usage_tokens == 0),
                    stage_label=stage_label,
                )
                if finish_reason == "length" and (cur_max_tokens is None or int(cur_max_tokens) < 4096) and trunc_boosts < 2:
                    raise _LLMLengthTruncatedError("Ответ модели обрезан по лимиту длины (finish_reason=length)")
                try:
                    return pg.repair_and_parse_json(full_content)
                except (json.JSONDecodeError, ValueError) as exc_p:
                    if finish_reason == "length":
                        raise _LLMLengthTruncatedError("Ответ модели обрезан по лимиту длины") from exc_p
                    raise
            except (core.StopRequested, core.ServerUnavailable, core.AuthFailed):
                raise
            except _LLMLengthTruncatedError as e:
                if resp is not None:
                    try:
                        resp.close()
                    except Exception:
                        pass
                cur_mt_val = int(cur_max_tokens or 0)
                if cur_mt_val < 4096 and trunc_boosts < 2:
                    new_mt = min(4096, max(2048, cur_mt_val * 2 if cur_mt_val > 0 else 2048))
                    cur_max_tokens = new_mt
                    aip.set_cached_forced_max_tokens(eff_base_url, model, new_mt)
                    wall_limit = max(wall_limit, 150.0)
                    trunc_boosts += 1
                    self._emit_event({
                        "type": "ai_phase",
                        "phase": "retry",
                        "stage": stage_label,
                        "attempt": attempt,
                        "max_attempts": attempts_n,
                        "detail": f"Модель рассуждает (finish_reason=length) — поднимаю max_tokens до {new_mt}…",
                    })
                    self.warn(
                        f"Модель потратила лимит токенов на рассуждения — увеличиваю max_tokens до {new_mt} и повторяю запрос",
                        detail=f"{stage_label}: {e}",
                    )
                    continue
                attempt_idx += 1
                cur_temp = min(0.25, max(cur_temp, float(temperature)) + 0.15)
                self._emit_event({
                    "type": "ai_phase",
                    "phase": "retry",
                    "stage": stage_label,
                    "attempt": attempt,
                    "max_attempts": attempts_n,
                    "detail": f"Прерываю обрезанный ответ, повторяю ({attempt}/{attempts_n})…",
                })
                self.warn(
                    f"Ответ модели обрезан по лимиту длины — повторяю запрос ({attempt} из {attempts_n})",
                    detail=f"{stage_label}: {e}",
                )
            except _LLMRunawayError as e:
                attempt_idx += 1
                if resp is not None:
                    try:
                        resp.close()
                    except Exception:
                        pass
                cur_temp = min(0.25, max(cur_temp, float(temperature)) + 0.15)
                self._emit_event({
                    "type": "ai_phase",
                    "phase": "retry",
                    "stage": stage_label,
                    "attempt": attempt,
                    "max_attempts": attempts_n,
                    "detail": f"Прерываю длинный/зацикленный ответ, повторяю ({attempt}/{attempts_n})…",
                })
                self.warn(
                    f"Модель зациклилась или превысила лимит — повторяю запрос ({attempt} из {attempts_n})",
                    detail=f"{stage_label}: {e}",
                )
            except (json.JSONDecodeError, ValueError) as e:
                attempt_idx += 1
                cur_temp = min(0.25, max(cur_temp, float(temperature)) + 0.15)
                self._emit_event({
                    "type": "ai_phase",
                    "phase": "retry",
                    "stage": stage_label,
                    "attempt": attempt,
                    "max_attempts": attempts_n,
                    "detail": f"ИИ ответил некорректно, повторяю ({attempt}/{attempts_n})…",
                })
                self.warn(
                    f"ИИ ответил некорректно, повторяю запрос ({attempt} из {attempts_n})",
                    detail=f"{stage_label}: {type(e).__name__}: {e}",
                )
            except Exception as e:
                if is_transient_network_error(e):
                    if transport_retries >= len(_NETWORK_RETRY_DELAYS):
                        raise core.ServerUnavailable(str(e)) from e
                    delay_sec = network_retry_delay(e, transport_retries)
                    status_code = _http_status_code(e)
                    transport_retries += 1
                    self._emit_event({
                        "type": "ai_phase",
                        "phase": "retry",
                        "stage": stage_label,
                        "attempt": transport_retries,
                        "max_attempts": len(_NETWORK_RETRY_DELAYS) + 1,
                        "detail": (
                            "Связь с ИИ прервалась"
                            + (f" (HTTP {status_code})" if status_code else "")
                            + f" — повтор через {delay_sec:g} с…"
                        ),
                    })
                    self.warn(
                        "Связь с ИИ прервалась — повторяю запрос",
                        detail=f"{stage_label}: {type(e).__name__}, HTTP {status_code or '-'}, пауза {delay_sec:g} с",
                    )
                    self._wait_network_retry(delay_sec)
                    continue
                attempt_idx += 1
                kind, msg = core.classify_api_error(e)
                if kind == "auth":
                    raise core.AuthFailed(msg) from e
                if kind == "connection":
                    raise core.ServerUnavailable(str(e)) from e
                self._emit_event({
                    "type": "ai_phase",
                    "phase": "retry",
                    "stage": stage_label,
                    "attempt": attempt,
                    "max_attempts": attempts_n,
                    "detail": f"Ошибка ответа модели, повторяю ({attempt}/{attempts_n})…",
                })
                self.warn(
                    f"Ошибка ответа модели, повторяю ({attempt} из {attempts_n})",
                    detail=f"{stage_label}: {type(e).__name__}: {e}",
                )
        return None

    def collect_heading_candidates(self, root) -> list[tuple]:
        """Фильтрует реплики диалогов, сноски [1], вопросы и обычные повествовательные предложения."""
        base_cands = super().collect_heading_candidates(root)
        filtered = []
        for p, txt in base_cands:
            s = txt.strip()
            if not s:
                continue
            if s.startswith(("—", "–", "- ", "«", '"', "„")):
                continue
            if re.search(r"\[\d+\]$", s):
                continue
            if s[-1] in "?…":
                continue
            if s.endswith(".") and not _STRUCTURAL_HEADING_RE.match(s):
                if not (s.isupper() and any(ch.isalpha() for ch in s)):
                    continue
            filtered.append((p, s))
        return filtered

    def apply_headings(self, root, confirmed_ps: list) -> int:
        made = super().apply_headings(root, confirmed_ps)
        if made:
            normalize_fb2_sections(root)
        return made

    @staticmethod
    def _heading_context_info(p_el) -> tuple[bool, str]:
        """Возвращает (первый_в_секции, текстовая_подсказка_контекста)."""
        prev = p_el.getprevious()
        while prev is not None and _local_name(prev.tag) in _SEC_HEADER_TAGS:
            prev = prev.getprevious()
        if prev is None:
            return True, "[НАЧАЛО РАЗДЕЛА]"
        prev_txt = " ".join("".join(prev.itertext()).split()).strip()
        if not prev_txt:
            return True, "[НАЧАЛО РАЗДЕЛА]"
        tail = prev_txt[-40:]
        prefix = "…" if len(prev_txt) > 40 else ""
        return False, f"[после: «{prefix}{tail}»]"

    def detect_headings(
        self,
        root,
        client,
        model,
        *,
        apply_live: bool = False,
        tree=None,
        stats: dict | None = None,
        progress_range: tuple[float, float] | None = None,
        batch_size: int = 25,
        fast_no_think: bool = True,
    ) -> list:
        cands = self.collect_heading_candidates(root)
        if not cands:
            return []
        system = (
            "Ты — строгий литературный редактор структуры книги. Среди пронумерованных абзацев выбери ТОЛЬКО "
            "настоящие структурные заголовки глав, частей, книг, прологов, эпилогов, примечаний и подглав.\n"
            "ЗАПРЕЩЕНО выбирать обычные предложения текста, авторские реплики, мысли или эмоциональные восклицания посреди повествования "
            "(например, «Кстати!», «Настоящий сталкер.», «Триумфальный поиск артефактов начинался!» — это НЕ заголовки).\n"
            "Учитывай контекст в квадратных скобках: [НАЧАЛО РАЗДЕЛА] или [после: «...»].\n"
            'Ответь СТРОГО JSON: {"heading_indices": [номера]}. Без другого текста.'
        )
        confirmed = []
        bs = max(5, min(60, int(batch_size or 25)))
        total_batches = (len(cands) + bs - 1) // bs

        for b_idx, start in enumerate(range(0, len(cands), bs), start=1):
            self._check_stop()
            batch = cands[start:start + bs]
            self._emit_event({
                "type": "batch",
                "stage_id": "headings",
                "stage_label": "Поиск глав",
                "batch_idx": b_idx,
                "batch_total": total_batches,
                "detail": f"Анализ {len(batch)} абзацев…",
            })
            if progress_range is not None:
                p0, p1 = progress_range
                self._progress(p0 + (p1 - p0) * ((b_idx - 1) / max(total_batches, 1)))

            t_b = time.perf_counter()
            meta_rows = []
            lines = []
            for i, (el, txt) in enumerate(batch):
                is_first, ctx_hint = self._heading_context_info(el)
                meta_rows.append((el, txt, is_first))
                lines.append(f"{i}|{ctx_hint} {txt}")
            listing = "\n".join(lines)
            data = self._ask_llm(
                client,
                model,
                system,
                f"Абзацы:\n{listing}",
                stage_label=f"Главы ({b_idx}/{total_batches})",
                no_think=fast_no_think,
                max_tokens=1024 if fast_no_think else 3072,
            )
            b_dur = time.perf_counter() - t_b
            self._emit_event({
                "type": "batch_done",
                "stage_id": "headings",
                "batch_idx": b_idx,
                "batch_total": total_batches,
                "duration": b_dur,
            })

            if not data:
                continue
            try:
                idxs = [int(i) for i in (data.get("heading_indices") or [])]
            except (TypeError, ValueError):
                self.warn("Модель вернула некорректные heading_indices — батч пропущен")
                continue

            batch_confirmed = []
            last_txt = ""
            for i in idxs:
                if 0 <= i < len(meta_rows):
                    el, txt, is_first = meta_rows[i]
                    # Пост-фильтр: отбрасываем восклицания и точки посреди раздела без структурного префикса
                    if not _STRUCTURAL_HEADING_RE.match(txt):
                        if (txt.endswith("!") or txt.endswith(".")) and not is_first:
                            continue
                    if el not in confirmed:
                        confirmed.append(el)
                        batch_confirmed.append((el, txt))
                        last_txt = txt

            if apply_live and batch_confirmed:
                made = self.apply_headings(root, [el for el, _ in batch_confirmed])
                if stats is not None:
                    stats["headings_found"] += len(batch_confirmed)
                    stats["paragraphs_fixed"] += made
                    self._emit_event({"type": "stats", "stats": dict(stats)})
                for _, txt in batch_confirmed:
                    self._emit_event({
                        "type": "edit",
                        "kind": "heading",
                        "summary": f"Оформлена глава «{txt[:60]}»",
                        "before": f"Обычный абзац: {txt}",
                        "after": f"Заголовок главы: {txt}",
                        "search_text": txt,
                        "chapter": txt[:80] or "Главы",
                        "p_idx": None,
                        "context_before": "",
                        "context_after": "",
                        "revertible": False,
                    })
                if tree is not None and stats is not None:
                    self._emit_preview(
                        f"В работе: главы ({b_idx}/{total_batches})",
                        tree,
                        stats,
                        highlight_text=last_txt,
                    )

            if progress_range is not None:
                p0, p1 = progress_range
                self._progress(p0 + (p1 - p0) * (b_idx / max(total_batches, 1)))
        return confirmed

    def merge_ocr_pairs(
        self,
        root,
        client,
        model,
        *,
        apply_live: bool = False,
        tree=None,
        stats: dict | None = None,
        progress_range: tuple[float, float] | None = None,
        batch_size: int = 25,
        fast_no_think: bool = True,
    ) -> int:
        pairs = self.collect_ocr_pairs(root)
        if not pairs:
            return 0
        system = (
            "Часть абзацев была разорвана при OCR. Среди пронумерованных пар реши, "
            "какие из них на самом деле одно предложение, разорванное надвое. "
            'Ответь СТРОГО JSON: {"merge_pairs": [номера пар]}. Без другого текста.'
        )
        confirmed = set()
        merged = 0
        bs = max(5, min(60, int(batch_size or 25)))
        total_batches = (len(pairs) + bs - 1) // bs

        def _merge_one(a, b) -> tuple[str, str, str, str]:
            pa, pb = a.getparent(), b.getparent()
            if (
                pa is None or pb is None or pa is not pb
                or _is_protected_paragraph(a) or _is_protected_paragraph(b)
                or any(_local_name(x.tag) in {"epigraph", "cite"} for x in a.iterancestors())
                or any(_local_name(x.tag) in {"epigraph", "cite"} for x in b.iterancestors())
            ):
                return "", "", "", "Общее"
            ch = get_section_title(a)
            ta = "".join(a.itertext()).strip()
            tb = "".join(b.itertext()).strip()
            joined = f"{ta} {tb}"
            a.text = joined
            pb.remove(b)
            return ta, tb, joined, ch

        for b_idx, start in enumerate(range(0, len(pairs), bs), start=1):
            self._check_stop()
            batch = pairs[start:start + bs]
            self._emit_event({
                "type": "batch",
                "stage_id": "ocr",
                "stage_label": "Склейка OCR",
                "batch_idx": b_idx,
                "batch_total": total_batches,
                "detail": f"Проверка {len(batch)} разорванных строк…",
            })
            if progress_range is not None:
                p0, p1 = progress_range
                self._progress(p0 + (p1 - p0) * ((b_idx - 1) / max(total_batches, 1)))

            t_b = time.perf_counter()
            lines = []
            for i, (a, b) in enumerate(batch):
                ta = "".join(a.itertext()).strip()
                tb = "".join(b.itertext()).strip()
                lines.append(f"{i}|{ta}||{tb}")
            data = self._ask_llm(
                client,
                model,
                system,
                "Пары абзацев:\n" + "\n".join(lines),
                stage_label=f"OCR ({b_idx}/{total_batches})",
                no_think=fast_no_think,
                max_tokens=1024 if fast_no_think else 3072,
            )
            b_dur = time.perf_counter() - t_b
            self._emit_event({
                "type": "batch_done",
                "stage_id": "ocr",
                "batch_idx": b_idx,
                "batch_total": total_batches,
                "duration": b_dur,
            })

            if not data:
                continue
            try:
                idxs = [int(i) for i in (data.get("merge_pairs") or [])]
            except (TypeError, ValueError):
                self.warn("Модель вернула некорректные merge_pairs — батч пропущен")
                continue

            batch_global = []
            for i in idxs:
                if 0 <= i < len(batch):
                    g = start + i
                    if g not in confirmed:
                        confirmed.add(g)
                        batch_global.append(g)

            if apply_live and batch_global:
                last_snippet = ""
                for g in sorted(batch_global, reverse=True):
                    a, b = pairs[g]
                    ta, tb, joined, ch = _merge_one(a, b)
                    if joined:
                        merged += 1
                        last_snippet = joined
                        self._emit_event({
                            "type": "edit",
                            "kind": "ocr",
                            "summary": f"Склеена строка «{joined[:55]}…»",
                            "before": f"{ta}\n↵ {tb}",
                            "after": joined,
                            "search_text": joined[:55],
                            "chapter": ch,
                            "p_idx": None,
                            "context_before": "",
                            "context_after": "",
                            "revertible": False,
                        })
                if stats is not None and merged:
                    stats["ocr_merged"] = merged
                    self._emit_event({"type": "stats", "stats": dict(stats)})
                if tree is not None and stats is not None and last_snippet:
                    self._emit_preview(
                        f"В работе: OCR ({b_idx}/{total_batches})",
                        tree,
                        stats,
                        highlight_text=last_snippet,
                    )

            if progress_range is not None:
                p0, p1 = progress_range
                self._progress(p0 + (p1 - p0) * (b_idx / max(total_batches, 1)))

        if not apply_live:
            for i in sorted(confirmed, reverse=True):
                a, b = pairs[i]
                if _merge_one(a, b)[2]:
                    merged += 1

        if merged:
            self.info(f"Склеено OCR-разрывов строк: {merged}")
        return merged

    def fix_broken_links(self, root) -> int:
        ids = {el.get("id") for el in root.iter() if el.get("id")}
        removed = 0
        for a in list(root.iter(f"{F}a")):
            href = a.get(L_HREF) or ""
            if not href.startswith("#"):
                continue
            target = href[1:]
            if target and target in ids:
                continue
            chapter = get_section_title(a)
            inner_text = "".join(a.itertext())
            parent = a.getparent()
            if parent is None:
                continue
            idx = parent.index(a)
            tail_txt = core._tail_str(a.tail)
            parent.remove(a)
            merged = inner_text + tail_txt
            if idx > 0:
                prev = parent[idx - 1]
                prev.tail = (core._tail_str(prev.tail) or "") + merged
            else:
                parent.text = (parent.text or "") + merged
            removed += 1
            snippet = inner_text.strip()[:70] or "(пустая ссылка)"
            self.info(f"Битая ссылка {href or '(пусто)'} заменена текстом: «{snippet}»")
            self._emit_event({
                "type": "edit",
                "kind": "link",
                "summary": f"Удалена битая ссылка {href or '(пусто)'}",
                "before": f"Битая ссылка ({href or '#'}): {snippet}",
                "after": f"Обычный текст: {snippet}",
                "search_text": snippet,
                "chapter": chapter,
                "p_idx": None,
                "context_before": "",
                "context_after": "",
                "revertible": False,
            })
        return removed

    def restore_metadata(self, root, client, model, *, fast_no_think: bool = True) -> int:
        ti = root.find(f".//{F}title-info")
        if ti is None:
            return 0
        bt = ti.find(f"{F}book-title")
        authors = ti.findall(f"{F}author")
        has_author = any(
            ((a.findtext(f"{F}first-name") or "").strip() or
             (a.findtext(f"{F}last-name") or "").strip())
            for a in authors
        )
        need_title = bt is None or not (bt.text or "").strip()
        if not need_title and has_author:
            return 0
        sample = self._body_sample(root, 1500)
        system = (
            "Ты заполняешь метаданные электронной книги FictionBook 2.0. "
            'Ответь СТРОГО JSON-объектом вида {"title": "...", '
            '"first_name": "...", "last_name": "...", "annotation": "..."}. '
            "Без какого-либо другого текста."
        )
        user = (
            f"Фрагмент начала книги:\n{sample}"
            if sample
            else "Метаданные пусты, фрагмент недоступен. Предложи правдоподобные значения."
        )
        data = self._ask_llm(
            client,
            model,
            system,
            user,
            stage_label="Метаданные",
            no_think=fast_no_think,
            max_tokens=1024 if fast_no_think else 3072,
        )
        if not data:
            return 0
        fixed = 0
        title = str(data.get("title") or "").strip()
        if need_title and title:
            if bt is None:
                bt = etree.SubElement(ti, f"{F}book-title")
            bt.text = title
            fixed += 1
            self._emit_event({
                "type": "edit",
                "kind": "metadata",
                "summary": f"Восстановлено название «{title[:60]}»",
                "before": "Название книги: (не заполнено)",
                "after": f"Название книги: {title}",
                "search_text": title,
                "chapter": "Метаданные",
                "p_idx": None,
                "context_before": "",
                "context_after": "",
                "revertible": False,
            })
        first = str(data.get("first_name") or "").strip()
        last = str(data.get("last_name") or "").strip()
        if not has_author and (first or last):
            a = authors[0] if authors else etree.SubElement(ti, f"{F}author")
            fn, ln = a.find(f"{F}first-name"), a.find(f"{F}last-name")
            if first:
                if fn is None:
                    fn = etree.Element(f"{F}first-name")
                    a.insert(0, fn)
                fn.text = first
            if last:
                if ln is None:
                    ln = etree.SubElement(a, f"{F}last-name")
                ln.text = last
            fixed += 1
            author_s = f"{first} {last}".strip()
            self._emit_event({
                "type": "edit",
                "kind": "metadata",
                "summary": f"Восстановлен автор: {author_s}",
                "before": "Автор книги: (не указан)",
                "after": f"Автор книги: {author_s}",
                "search_text": author_s,
                "chapter": "Метаданные",
                "p_idx": None,
                "context_before": "",
                "context_after": "",
                "revertible": False,
            })
        ann = ti.find(f"{F}annotation")
        ann_text = str(data.get("annotation") or "").strip()
        if ann_text and (ann is None or not "".join(ann.itertext()).strip()):
            if ann is None:
                ann = etree.Element(f"{F}annotation")
                ti.append(ann)
            for c in list(ann):
                ann.remove(c)
            p_el = etree.SubElement(ann, f"{F}p")
            p_el.text = ann_text[:600]
            fixed += 1
            self._emit_event({
                "type": "edit",
                "kind": "metadata",
                "summary": "Добавлена аннотация книги",
                "before": "Аннотация: (отсутствует)",
                "after": ann_text[:180],
                "search_text": ann_text[:50],
                "chapter": "Метаданные",
                "p_idx": None,
                "context_before": "",
                "context_after": "",
                "revertible": False,
            })
        if fixed:
            self.info(f"ИИ восстановил поля метаданных: {fixed}")
        return fixed

    # -- Типографика и ИИ-корректура текста ----------------------------------

    def fix_typography_pass(self, root, stats: dict | None = None) -> int:
        """Безопасная очистка типографики и пробелов в абзацах <body>."""
        fixed = 0
        sample_cards: list[dict] = []
        ctx_map = build_paragraph_context_map(root)
        for p, info in ctx_map.items():
            if any(_local_name(a.tag) in _TYPOGRAPHY_SKIP_ANCESTORS for a in p.iterancestors()):
                continue
            if any(
                _local_name(a.tag) == "body" and (a.get("name") or "").strip().lower() == "notes"
                for a in p.iterancestors()
            ):
                continue
            old_txt = p.text or ""
            if not old_txt.strip():
                continue
            new_txt = fix_typography_text(old_txt)
            if new_txt and new_txt != old_txt:
                p.text = new_txt
                fixed += 1
                if len(sample_cards) < 250:
                    g_key, g_lbl, t_reason = pg.classify_typography_change(old_txt, new_txt)
                    b_html, a_html = render_inline_word_diff(old_txt, new_txt)
                    sent_b, sent_a = pg.extract_changed_sentence(old_txt, new_txt)
                    sb_html, sa_html = render_inline_word_diff(sent_b, sent_a)
                    sample_cards.append({
                        "type": "edit",
                        "kind": "typography",
                        "category": "типографика",
                        "reason": t_reason,
                        "group_key": g_key,
                        "group_label": g_lbl,
                        "confidence": "confident",
                        "decision": "accepted",
                        "summary": t_reason,
                        "before": old_txt,
                        "after": new_txt,
                        "span_before": old_txt,
                        "span_after": new_txt,
                        "before_html": b_html,
                        "after_html": a_html,
                        "sentence_before": sent_b,
                        "sentence_after": sent_a,
                        "sentence_before_html": sb_html,
                        "sentence_after_html": sa_html,
                        "search_text": new_txt[:55],
                        "chapter": info["chapter"],
                        "p_idx": info["p_idx"],
                        "context_before": info["context_before"],
                        "context_after": info["context_after"],
                        "revertible": True,
                    })
        for card in sample_cards:
            self._emit_event(card)
        if fixed > len(sample_cards):
            self._emit_event({
                "type": "edit",
                "kind": "typography",
                "summary": f"Массовая типографика: исправлено ещё {fixed - len(sample_cards)} абзацев",
                "before": f"Всего обработано абзацев с лишними пробелами/переносами/кавычками: {fixed}",
                "after": f"Нормализована типографика в {fixed} абзацах",
                "search_text": "",
                "chapter": "Типографика (массово)",
                "p_idx": None,
                "context_before": "",
                "context_after": "",
                "revertible": False,
            })
        if fixed:
            if stats is not None:
                stats["typography_fixed"] = stats.get("typography_fixed", 0) + fixed
                stats["paragraphs_fixed"] = stats.get("paragraphs_fixed", 0) + fixed
            self.info(f"Типографика: очищено абзацев ({fixed})")
        return fixed

    def _ask_proofread_batch_with_split(
        self,
        client,
        model: str,
        system: str,
        sub_batch: list[tuple[etree._Element, str, dict]],
        *,
        stage_label: str,
        no_think: bool,
        protected_names: list[str] | None = None,
    ) -> list[dict]:
        """Запрашивает правки для батча с дедуплицированным контекстом и json_schema."""
        parts: list[str] = []
        if protected_names:
            batch_low = " ".join(txt.lower() for _, txt, _ in sub_batch)
            batch_names: list[str] = []
            for name in protected_names:
                stem = (name[: max(2, len(name) - 2)] if len(name) > 2 else name).lower()
                if stem and stem in batch_low:
                    batch_names.append(name)
                    if len(batch_names) >= 25:
                        break
            if batch_names:
                parts.append("Имена и термины книги (НЕ МЕНЯТЬ): " + ", ".join(batch_names))

        parts.append("Абзацы для проверки ([контекст...] только для смысла, НЕ правь их):")
        batch_p_indices = [info.get("p_idx") for _, _, info in sub_batch]
        for i, (_, txt, info) in enumerate(sub_batch):
            cur_p_idx = info.get("p_idx")
            prev_in_batch = (
                i > 0
                and cur_p_idx is not None
                and batch_p_indices[i - 1] is not None
                and int(batch_p_indices[i - 1]) == int(cur_p_idx) - 1
            )
            next_in_batch = (
                i + 1 < len(sub_batch)
                and cur_p_idx is not None
                and batch_p_indices[i + 1] is not None
                and int(batch_p_indices[i + 1]) == int(cur_p_idx) + 1
            )
            ctx_bits: list[str] = []
            if not prev_in_batch:
                ctx_b = str(info.get("context_before") or "").strip()[:90]
                if ctx_b:
                    ctx_bits.append(f"до=«{ctx_b}»")
            if not next_in_batch:
                ctx_a = str(info.get("context_after") or "").strip()[:90]
                if ctx_a:
                    ctx_bits.append(f"после=«{ctx_a}»")
            if ctx_bits:
                parts.append(f"[контекст #{i}: {'; '.join(ctx_bits)}]")
            parts.append(f"{i}|{txt}")
        user_prompt = "\n".join(parts)

        pr_max_tokens = (
            max(512, min(1600, len(sub_batch) * 75 + 256))
            if no_think
            else max(2048, min(4096, len(sub_batch) * 150 + 1024))
        )
        data = self._ask_llm(
            client,
            model,
            system,
            user_prompt,
            stage_label=stage_label,
            no_think=no_think,
            json_schema=pg.PROOFREAD_JSON_SCHEMA,
            temperature=0.0,
            max_attempts=2,
            max_tokens=pr_max_tokens,
        )
        if data is None:
            if len(sub_batch) > 1:
                mid = len(sub_batch) // 2
                self._emit_event({
                    "type": "ai_phase",
                    "phase": "split",
                    "stage": stage_label,
                    "detail": f"Дроблю порцию ({len(sub_batch)} → {mid} абз.)…",
                })
                self.info(
                    f"Уменьшаю размер фрагмента для ИИ ({len(sub_batch)} → {mid})",
                    detail=f"{stage_label}: дробление батча из-за некорректного ответа",
                )
                left = self._ask_proofread_batch_with_split(
                    client, model, system, sub_batch[:mid],
                    stage_label=stage_label, no_think=no_think, protected_names=protected_names,
                )
                right = self._ask_proofread_batch_with_split(
                    client, model, system, sub_batch[mid:],
                    stage_label=stage_label, no_think=no_think, protected_names=protected_names,
                )
                return left + right
            self.warn(
                "Один абзац пропущен из-за некорректного ответа ИИ",
                detail=f"{stage_label}: пропущен абзац p_idx={sub_batch[0][2].get('p_idx')}",
            )
            return []

        raw_edits = data.get("edits")
        if not isinstance(raw_edits, list):
            return []

        grouped: dict[int, list[dict]] = {}
        for item in raw_edits:
            if not isinstance(item, dict):
                continue
            try:
                pid = int(item.get("paragraph_id"))
            except (TypeError, ValueError):
                continue
            if 0 <= pid < len(sub_batch):
                grouped.setdefault(pid, []).append(item)
        return [
            {"local_idx": pid, "item": sub_batch[pid], "edits": ed_list}
            for pid, ed_list in sorted(grouped.items())
        ]

    def _verify_review_edit_with_llm(
        self,
        client,
        model: str,
        paragraph: str,
        edit: dict,
        *,
        no_think: bool = True,
    ) -> bool:
        """Вторая проверка сомнительной правки в режиме «Полная»: допустима ли правка (да/нет)."""
        system = (
            "Ты — строгий главный редактор. Проверь ОДНУ предложенную правку. "
            "Отвечай «allow: false», если меняется падеж, число, род, время, имя собственное, "
            "авторский стиль или смысл. Отвечай «allow: true», только если исправлена бесспорная "
            'опечатка или ошибка пунктуации. Ответь СТРОГО JSON {"allow": true/false, "reason": "..."}.'
        )
        user = (
            f"Абзац: {paragraph}\n"
            f"Правка ({edit.get('category', '')}): «{edit.get('before', '')}» → «{edit.get('after', '')}»\n"
            f"Причина: {edit.get('reason', '')}"
        )
        self._emit_event({
            "type": "ai_phase",
            "phase": "verify",
            "stage": "Проверка правки",
            "detail": "Перепроверяю спорную правку…",
        })
        res = self._ask_llm(
            client,
            model,
            system,
            user,
            stage_label="Проверка правки",
            no_think=no_think,
            json_schema=pg.PROOFREAD_VERIFY_JSON_SCHEMA,
            temperature=0.0,
            max_attempts=2,
            max_tokens=256 if no_think else 1024,
        )
        if not isinstance(res, dict):
            return True
        if "allow" in res:
            return bool(res.get("allow"))
        return True

    def _verify_review_edits_batch_with_llm(
        self,
        client,
        model: str,
        items: list[tuple[str, dict]],
        *,
        no_think: bool = True,
    ) -> list[bool]:
        """Проверяет пачку сомнительных правок ОДНИМ запросом; при нестандартном ответе — фолбэк по одной."""
        if not items:
            return []
        if len(items) == 1:
            para, ed = items[0]
            return [self._verify_review_edit_with_llm(client, model, para, ed, no_think=no_think)]

        system = (
            "Ты — строгий главный редактор. Проверь предложенные правки (id 0..N).\n"
            "Отвечай allow: false, если меняется падеж, число, род, время, имя собственное, "
            "авторский стиль или смысл. Отвечай allow: true, только если исправлена бесспорная "
            "опечатка или ошибка пунктуации.\n"
            'Ответь СТРОГО JSON {"results": [{"id": int, "allow": bool, "reason": str}]}.'
        )
        rows: list[str] = []
        for idx, (para, ed) in enumerate(items):
            sp_b = str(ed.get("before") or "")
            sp_a = str(ed.get("after") or "")
            prop = para.replace(sp_b, sp_a, 1) if sp_b and para.count(sp_b) == 1 else para
            sent_b = pg.extract_changed_sentence(para, prop, sp_b, sp_a)[0][:240]
            rows.append(
                f"{idx}|({ed.get('category', '')}) «{sp_b}» → «{sp_a}» | Контекст: {sent_b}"
            )
        self._emit_event({
            "type": "ai_phase",
            "phase": "verify",
            "stage": f"Проверка правок ({len(items)})",
            "detail": f"Перепроверяю спорные правки ({len(items)})…",
        })
        res = self._ask_llm(
            client,
            model,
            system,
            "\n".join(rows),
            stage_label=f"Проверка правок ({len(items)})",
            no_think=no_think,
            json_schema=pg.PROOFREAD_VERIFY_BATCH_JSON_SCHEMA,
            temperature=0.0,
            max_attempts=2,
            max_tokens=max(256, min(1200, len(items) * 80 + 128)) if no_think else 2048,
        )
        if isinstance(res, dict) and isinstance(res.get("results"), list):
            decisions = [True] * len(items)
            for row in res["results"]:
                if not isinstance(row, dict):
                    continue
                try:
                    rid = int(row.get("id"))
                except (TypeError, ValueError):
                    continue
                if 0 <= rid < len(items) and "allow" in row:
                    decisions[rid] = bool(row.get("allow"))
            return decisions
        return [
            self._verify_review_edit_with_llm(client, model, para, ed, no_think=no_think)
            for para, ed in items
        ]

    @staticmethod
    def _build_arbiter_context(para: str, before: str, radius: int = 75) -> str:
        pos = para.find(before)
        if pos < 0:
            return para[: (2 * radius) + len(before)]
        left = max(0, pos - radius)
        right = min(len(para), pos + len(before) + radius)
        frag = para[left:right]
        if left > 0:
            frag = "… " + frag
        if right < len(para):
            frag = frag + " …"
        return frag

    def _arbitrate_pending_edits_with_llm(
        self,
        client,
        model: str,
        items: list[dict],
        *,
        batch_size: int = 45,
        no_think: bool = True,
    ) -> list[tuple[str, str]]:
        """Пакетный ИИ-арбитр для спорных правок: возвращает список (decision, reason)."""
        if not items or client is None:
            return [("review", str(it.get("reason") or "")) for it in (items or [])]

        chunk_sz = max(10, min(50, int(batch_size or 45)))
        system = (
            "Ты — главный редактор (ИИ-арбитр) художественных книг на русском языке.\n"
            "Для каждой предложенной правки id вынеси точное решение:\n"
            "- \"accept\" — правка бесспорно верна (явная опечатка, обязательная запятая, типографика), не меняет смысл, падеж и диалог.\n"
            "- \"reject\" — гиперкоррекция, вмешательство в авторский стиль/прямую речь/архаизмы или спорная/лишняя замена.\n"
            "- \"review\" — действительно неоднозначный случай, который должен проверить человек.\n"
            "Ответь СТРОГО JSON {\"results\": [{\"id\": int, \"decision\": \"accept\"|\"reject\"|\"review\", \"reason\": str}]}."
        )
        out: list[tuple[str, str]] = [("review", str(it.get("reason") or "")) for it in items]
        total = len(items)

        for start in range(0, total, chunk_sz):
            self._check_stop()
            end = min(total, start + chunk_sz)
            chunk = items[start:end]
            rows: list[str] = []
            for local_id, it in enumerate(chunk):
                ctx = self._build_arbiter_context(
                    str(it.get("base_para") or ""),
                    str(it.get("span_b") or ""),
                    radius=75,
                )
                rows.append(
                    f"{local_id}|[{it.get('category', '')}] «{it.get('span_b', '')}» → «{it.get('span_a', '')}» | Контекст: {ctx}"
                )
            self._emit_event({
                "type": "ai_phase",
                "phase": "verify",
                "stage": f"ИИ-арбитр ({start + 1}–{end}/{total})",
                "detail": f"ИИ-арбитр разбирает спорные правки ({start + 1}–{end} из {total})…",
            })
            res = self._ask_llm(
                client,
                model,
                system,
                "\n".join(rows),
                stage_label=f"ИИ-арбитр ({start + 1}–{end}/{total})",
                no_think=bool(no_think),
                json_schema=pg.PROOFREAD_ARBITER_JSON_SCHEMA,
                temperature=0.0,
                max_attempts=2,
                max_tokens=max(512, min(2400, len(chunk) * 32 + 160)),
            )
            parsed = pg.parse_arbiter_response(res, len(chunk))
            for local_id, (dec, arb_reason) in parsed.items():
                fallback_r = str(chunk[local_id].get("reason") or "")
                out[start + local_id] = (dec, arb_reason or fallback_r)

        return out

    def proofread_text(
        self,
        root,
        client,
        model,
        *,
        apply_live: bool = True,
        tree=None,
        stats: dict | None = None,
        progress_range: tuple[float, float] | None = None,
        batch_size: int = 25,
        proofread_mode: str = "smart",
        fast_no_think: bool = True,
        source_path: Path | None = None,
        checkpoint_dir: Path | None = None,
        user_dictionary: list[str] | None = None,
        verify_review_edits: bool = True,
        ai_arbiter_enabled: bool = True,
        arbiter_threshold: int = 15,
        concurrency: int = 1,
    ) -> int:
        """Побатчевая ИИ-корректура: офлайн-проход, редкие OOV, пакетная 2-я проверка и чекпоинты."""
        mode = "full" if str(proofread_mode or "smart").lower() == "full" else "smart"
        self._proofread_checkpoint_payload = None
        workers = max(1, min(4, int(concurrency or 1)))
        preset_sig = make_checkpoint_preset_sig(
            mode,
            batch_size,
            custom_dictionary=user_dictionary,
            verify_review_edits=verify_review_edits,
            ai_arbiter_enabled=ai_arbiter_enabled,
            arbiter_threshold=arbiter_threshold,
            concurrency=workers,
        )
        ctx_map = build_paragraph_context_map(root)
        all_cands: list[tuple[etree._Element, str, dict]] = []
        for p, info in ctx_map.items():
            in_notes = any(
                _local_name(a.tag) == "body" and (a.get("name") or "").strip().lower() == "notes"
                for a in p.iterancestors()
            )
            if in_notes:
                continue
            if any(_local_name(a.tag) in _PROOFREAD_SKIP_ANCESTORS for a in p.iterancestors()):
                continue
            txt = (p.text or "").strip()
            if len(txt) >= 8:
                all_cands.append((p, txt, info))
        if not all_cands:
            return 0

        protected_forms, book_proper_nouns = pg.extract_book_proper_nouns(
            [t for _, t, _ in all_cands],
            user_terms=user_dictionary,
        )
        if stats is not None:
            stats["book_proper_nouns"] = book_proper_nouns
        self._emit_event({"type": "book_dictionary", "names": book_proper_nouns})

        ckpt = (
            load_proofread_checkpoint(source_path, mode, checkpoint_dir=checkpoint_dir, preset_sig=preset_sig)
            if source_path is not None
            else None
        )
        is_legacy_ckpt = bool(
            ckpt
            and not ckpt.get("offline_prepass_done")
            and 0 < int(ckpt.get("completed_batches", 0)) < max(1, int(ckpt.get("total_batches", 1)))
        )

        total_fixed = 0

        def _emit_proofread_card(
            *,
            el_info: dict,
            b_para: str,
            a_para: str,
            span_b: str,
            span_a: str,
            category: str,
            reason: str,
            confidence: str,
            decision: str,
        ) -> None:
            b_html, a_html = render_inline_word_diff(b_para, a_para)
            sb, sa = pg.extract_changed_sentence(b_para, a_para, span_b, span_a)
            sb_h, sa_h = render_inline_word_diff(sb, sa)
            g_key, g_lbl = pg.group_for_edit(category, reason, span_b, span_a)
            self._emit_event({
                "type": "edit",
                "kind": "proofread",
                "category": category,
                "confidence": confidence,
                "decision": decision,
                "reason": reason,
                "summary": reason,
                "group_key": g_key,
                "group_label": g_lbl,
                "before": b_para,
                "after": a_para,
                "span_before": span_b,
                "span_after": span_a,
                "before_html": b_html,
                "after_html": a_html,
                "sentence_before": sb,
                "sentence_after": sa,
                "sentence_before_html": sb_h,
                "sentence_after_html": sa_h,
                "search_text": a_para[:55],
                "chapter": el_info["chapter"],
                "p_idx": el_info["p_idx"],
                "context_before": el_info["context_before"],
                "context_after": el_info["context_after"],
                "revertible": True,
            })

        # 1) Мгновенный офлайн-проход для 100%-однозначных склеек («из за → из-за» и др.)
        if not is_legacy_ckpt:
            offline_fixed = 0
            last_off_txt = ""
            for idx, (el, txt, info) in enumerate(all_cands):
                off_edits = pg.find_offline_confident_edits(txt, protected_forms)
                if not off_edits:
                    continue
                cur_txt = txt
                para_changed = False
                for ed in off_edits:
                    sp_b = str(ed.get("before") or "")
                    sp_a = str(ed.get("after") or "")
                    if not sp_b or cur_txt.count(sp_b) != 1 or sp_b == sp_a:
                        continue
                    next_txt = cur_txt.replace(sp_b, sp_a, 1)
                    reason_s = str(ed.get("reason") or "Слитно или через дефис")
                    el.text = next_txt
                    para_changed = True
                    _emit_proofread_card(
                        el_info=info,
                        b_para=cur_txt,
                        a_para=next_txt,
                        span_b=sp_b,
                        span_a=sp_a,
                        category=str(ed.get("category") or "слитно-раздельно"),
                        reason=reason_s,
                        confidence="confident",
                        decision="accepted",
                    )
                    cur_txt = next_txt
                if para_changed and cur_txt != txt:
                    all_cands[idx] = (el, cur_txt, info)
                    offline_fixed += 1
                    total_fixed += 1
                    last_off_txt = cur_txt
            if offline_fixed:
                if stats is not None:
                    stats["text_corrected"] = stats.get("text_corrected", 0) + offline_fixed
                    stats["paragraphs_fixed"] = stats.get("paragraphs_fixed", 0) + offline_fixed
                    self._emit_event({"type": "stats", "stats": dict(stats)})
                if apply_live and tree is not None and stats is not None and last_off_txt:
                    self._emit_preview(
                        "В работе: быстрая очистка слов",
                        tree,
                        stats,
                        highlight_text=last_off_txt,
                    )
                self.info(f"Быстрый офлайн-проход: исправлено абзацев ({offline_fixed})")

        if mode == "smart":
            rare_oov = pg.build_rare_oov_set([t for _, t, _ in all_cands], protected_forms)
            cands = [
                item
                for item in all_cands
                if is_suspicious_paragraph_for_proofread(item[1], rare_oov_words=rare_oov)
            ]
            self.info(f"Умный фильтр корректуры: отобрано {len(cands)} из {len(all_cands)} абзацев")
            if not cands:
                if source_path is not None:
                    clear_proofread_checkpoint(
                        source_path, checkpoint_dir=checkpoint_dir, preset_sig=preset_sig
                    )
                return total_fixed
        else:
            cands = all_cands

        max_per_batch = max(10, min(60, int(batch_size or 25)))
        max_chars = max(8000, max_per_batch * 320)
        batches: list[list[tuple[etree._Element, str, dict]]] = []
        cur_batch: list[tuple[etree._Element, str, dict]] = []
        cur_len = 0
        for item in cands:
            ln = len(item[1])
            if cur_batch and (len(cur_batch) >= max_per_batch or cur_len + ln > max_chars):
                batches.append(cur_batch)
                cur_batch = []
                cur_len = 0
            cur_batch.append(item)
            cur_len += ln
        if cur_batch:
            batches.append(cur_batch)

        system = (
            "Ты — очень осторожный корректор художественных книг на русском языке.\n"
            "Главный принцип: сомневаешься — НЕ правь! Пустой список {\"edits\": []} абсолютно допустим.\n"
            "СТРОГО ЗАПРЕЩЕНО:\n"
            "- менять падеж, число, род, время, лицо и любые грамматические формы слов;\n"
            "- менять имена собственные и термины книги;\n"
            "- менять числа, цифры, прямую речь, диалоги, авторский стиль, лексику и порядок слов;\n"
            "- в полях before и after указывай ТОЛЬКО короткий фрагмент (1–5 слов вокруг ошибки), НИКОГДА не копируй весь абзац и не повторяй одинаковые правки.\n"
            "Исправляй ТОЛЬКО очевидную орфографию, слитно-раздельное написание, явные опечатки и бесспорную пунктуацию.\n"
            "Категории: \"пунктуация\" | \"слитно-раздельно\" | \"опечатка\" | \"типографика\".\n"
            "Уровень уверенности confidence: \"high\" | \"medium\" | \"low\".\n"
            "- Ставь \"high\" для бесспорных опечаток, типографики, слитно-раздельного написания и однозначной пунктуации;\n"
            "- Ставь \"medium\" или \"low\" ТОЛЬКО при сомнении в авторском стиле, диалоге или смысле.\n"
            "Поле before должно встречаться в абзаце ровно 1 раз. Поле reason — коротко по-русски (2–4 слова).\n\n"
            "Примеры:\n"
            "1) Абзац: «На замечание Велеса о неизбежности смерти старик промолчал.»\n"
            "   Ответ: {\"edits\": []} (форма «Велеса» верна — не менять!)\n"
            "2) Абзац: «— Ну ты даёшь, браток… — хмыкнул он.»\n"
            "   Ответ: {\"edits\": []} (диалог и авторская пунктуация — не трогать!)\n"
            "3) Абзац: «Он пришёл что бы помочь, и в последствии вспомнил и лес и поле и реку.»\n"
            "   Ответ: {\"edits\": [\n"
            "     {\"paragraph_id\": 0, \"before\": \"что бы\", \"after\": \"чтобы\", \"category\": \"слитно-раздельно\", \"reason\": \"Слитно\", \"confidence\": \"high\"},\n"
            "     {\"paragraph_id\": 0, \"before\": \"в последствии\", \"after\": \"впоследствии\", \"category\": \"слитно-раздельно\", \"reason\": \"Слитно\", \"confidence\": \"high\"},\n"
            "     {\"paragraph_id\": 0, \"before\": \"поле и реку\", \"after\": \"поле, и реку\", \"category\": \"пунктуация\", \"reason\": \"Запятая при повторе «и»\", \"confidence\": \"high\"}\n"
            "   ]}\n\n"
            "Ответь СТРОГО JSON {\"edits\": [{\"paragraph_id\": int, \"before\": str, \"after\": str, "
            "\"category\": str, \"reason\": str, \"confidence\": str}]} без дополнительного текста."
        )

        total_batches = len(batches)
        total_paras = sum(len(b) for b in batches)
        paras_before_batch: dict[int, int] = {}
        _acc_p = 0
        for _bi, _b in enumerate(batches, 1):
            paras_before_batch[_bi] = _acc_p
            _acc_p += len(_b)

        def _save_proofread_ckpt(completed: int) -> None:
            if source_path is None:
                return
            cur_frac = completed / max(total_batches, 1)
            if progress_range is not None:
                p0, p1 = progress_range
                cur_pct = int(round((p0 + (p1 - p0) * cur_frac) * 100))
            else:
                cur_pct = int(round(cur_frac * 100))
            usage_snap = self.get_usage_snapshot()
            payload = {
                "version": 3,
                "offline_prepass_done": True,
                "source_sha256": make_checkpoint_sig(source_path),
                "preset_sig": preset_sig,
                "proofread_mode": mode,
                "batch_size": int(batch_size or 25),
                "total_batches": total_batches,
                "completed_batches": int(completed),
                "completed_batch_indexes": list(range(1, int(completed) + 1)),
                "pct": cur_pct,
                "applied": copy.deepcopy(applied_map),
                "pending": copy.deepcopy(pending_records),
                "book_proper_nouns": list(book_proper_nouns or []),
                "usage": usage_snap,
                "ai_usage": dict(usage_snap),
                "cost_usd": usage_snap.get("cost_usd"),
                "updated_at": time.time(),
            }
            self._proofread_checkpoint_payload = copy.deepcopy(payload)
            save_proofread_checkpoint(
                source_path,
                payload,
                checkpoint_dir=checkpoint_dir,
                preset_sig=preset_sig,
            )

        def _batch_chapter(b_list) -> str:
            for _, _, _inf in b_list:
                ch = str(_inf.get("chapter") or "").strip()
                if ch and ch != "Общее":
                    return ch
            for _, _, _inf in b_list:
                ch = str(_inf.get("chapter") or "").strip()
                if ch:
                    return ch
            return ""

        completed_batches = 0
        applied_map: dict[str, dict] = {}
        pending_records: list[dict] = []
        deferred_pending: list[dict] = []
        cands_by_p_idx = {info["p_idx"]: (el, txt, info) for el, txt, info in all_cands}

        if (
            ckpt
            and int(ckpt.get("total_batches", 0)) == total_batches
            and 0 < int(ckpt.get("completed_batches", 0)) <= total_batches
        ):
            completed_batches = int(ckpt["completed_batches"])
            self._merge_usage_snapshot(ckpt.get("usage") or ckpt.get("ai_usage"))
            saved_applied = ckpt.get("applied") or {}
            restored_cnt = 0
            for p_idx_str, rec in saved_applied.items():
                try:
                    p_idx_i = int(p_idx_str)
                except (TypeError, ValueError):
                    continue
                target = cands_by_p_idx.get(p_idx_i)
                if not target or not isinstance(rec, dict):
                    continue
                el, cur_txt, info = target
                b_txt = str(rec.get("before") or "")
                a_txt = str(rec.get("after") or "")
                if b_txt and a_txt and cur_txt == b_txt and a_txt != b_txt:
                    el.text = a_txt
                    applied_map[p_idx_str] = dict(rec)
                    restored_cnt += 1
                    total_fixed += 1
                    _emit_proofread_card(
                        el_info=info,
                        b_para=b_txt,
                        a_para=a_txt,
                        span_b=str(rec.get("span_before") or b_txt),
                        span_a=str(rec.get("span_after") or a_txt),
                        category=str(rec.get("category") or "пунктуация"),
                        reason=str(rec.get("reason") or "Корректура"),
                        confidence="confident",
                        decision="accepted",
                    )
            saved_pending = ckpt.get("pending") or []
            if isinstance(saved_pending, list):
                for rec in saved_pending:
                    if not isinstance(rec, dict):
                        continue
                    try:
                        p_idx_i = int(rec.get("p_idx"))
                    except (TypeError, ValueError):
                        continue
                    target = cands_by_p_idx.get(p_idx_i)
                    if not target:
                        continue
                    el, _, info = target
                    cur_para = " ".join((el.text or "").split()).strip()
                    sp_b = str(rec.get("span_before") or "")
                    sp_a = str(rec.get("span_after") or "")
                    if sp_b and sp_a and cur_para.count(sp_b) == 1:
                        pending_records.append(dict(rec))
                        prop_para = cur_para.replace(sp_b, sp_a, 1)
                        _emit_proofread_card(
                            el_info=info,
                            b_para=cur_para,
                            a_para=prop_para,
                            span_b=sp_b,
                            span_a=sp_a,
                            category=str(rec.get("category") or "пунктуация"),
                            reason=str(rec.get("reason") or "Проверьте правку"),
                            confidence="review",
                            decision="pending",
                        )
                        if stats is not None:
                            stats["review_pending"] = stats.get("review_pending", 0) + 1
            if stats is not None and (restored_cnt or pending_records):
                stats["text_corrected"] = stats.get("text_corrected", 0) + restored_cnt
                stats["paragraphs_fixed"] = stats.get("paragraphs_fixed", 0) + restored_cnt
                self._emit_event({"type": "stats", "stats": dict(stats)})
            if progress_range is not None:
                p0, p1 = progress_range
                self._progress(p0 + (p1 - p0) * (completed_batches / max(total_batches, 1)))
            self.info(
                f"Продолжение корректуры с шага {completed_batches + 1} из {total_batches} "
                f"(восстановлено правок: {restored_cnt})"
            )

        b_cursor = completed_batches + 1
        while b_cursor <= total_batches:
            chunk_ids = list(range(b_cursor, min(total_batches + 1, b_cursor + workers)))
            b_cursor += len(chunk_ids)
            self._check_stop()

            if len(chunk_ids) == 1:
                b0 = chunk_ids[0]
                batch0 = batches[b0 - 1]
                self._emit_event({
                    "type": "batch",
                    "stage_id": "proofread",
                    "stage_label": "Корректура текста",
                    "batch_idx": b0,
                    "batch_total": total_batches,
                    "paragraphs_done": paras_before_batch.get(b0, 0),
                    "paragraphs_in_batch": len(batch0),
                    "paragraphs_total": total_paras,
                    "chapter": _batch_chapter(batch0),
                    "detail": f"Вычитка {len(batch0)} абзацев…",
                })
                if progress_range is not None:
                    p0, p1 = progress_range
                    self._progress(p0 + (p1 - p0) * ((b0 - 1) / max(total_batches, 1)))
                t_b = time.perf_counter()
                parsed_by_bid = {
                    b0: self._ask_proofread_batch_with_split(
                        client,
                        model,
                        system,
                        batch0,
                        stage_label=f"Корректура ({b0}/{total_batches})",
                        no_think=fast_no_think,
                        protected_names=book_proper_nouns,
                    )
                }
                self._emit_event({
                    "type": "batch_done",
                    "stage_id": "proofread",
                    "batch_idx": b0,
                    "batch_total": total_batches,
                    "paragraphs_done": paras_before_batch.get(b0, 0) + len(batch0),
                    "paragraphs_total": total_paras,
                    "duration": time.perf_counter() - t_b,
                })
            else:
                chunk_paras = sum(len(batches[i - 1]) for i in chunk_ids)
                self._emit_event({
                    "type": "batch",
                    "stage_id": "proofread",
                    "stage_label": "Корректура текста",
                    "batch_idx": chunk_ids[0],
                    "batch_total": total_batches,
                    "paragraphs_done": paras_before_batch.get(chunk_ids[0], 0),
                    "paragraphs_in_batch": chunk_paras,
                    "paragraphs_total": total_paras,
                    "chapter": _batch_chapter(batches[chunk_ids[0] - 1]),
                    "detail": f"Параллельная вычитка ({chunk_ids[0]}–{chunk_ids[-1]} из {total_batches})…",
                })
                if progress_range is not None:
                    p0, p1 = progress_range
                    self._progress(p0 + (p1 - p0) * ((chunk_ids[0] - 1) / max(total_batches, 1)))
                t_chunk = time.perf_counter()
                parsed_by_bid = {}
                with concurrent.futures.ThreadPoolExecutor(max_workers=len(chunk_ids)) as pool:
                    futs = {
                        b_i: pool.submit(
                            self._ask_proofread_batch_with_split,
                            client,
                            model,
                            system,
                            batches[b_i - 1],
                            stage_label=f"Корректура ({b_i}/{total_batches})",
                            no_think=fast_no_think,
                            protected_names=book_proper_nouns,
                        )
                        for b_i in chunk_ids
                    }
                    try:
                        for b_i in chunk_ids:
                            parsed_by_bid[b_i] = futs[b_i].result()
                    except Exception:
                        for fut in futs.values():
                            fut.cancel()
                        raise
                avg_dur = max(0.05, (time.perf_counter() - t_chunk) / len(chunk_ids))
                for b_i in chunk_ids:
                    self._emit_event({
                        "type": "batch_done",
                        "stage_id": "proofread",
                        "batch_idx": b_i,
                        "batch_total": total_batches,
                        "paragraphs_done": paras_before_batch.get(b_i, 0) + len(batches[b_i - 1]),
                        "paragraphs_total": total_paras,
                        "duration": avg_dur,
                    })

            for b_idx in chunk_ids:
                guard_before = int(stats.get("guard_rejected", 0) or 0) if stats is not None else 0
                parsed_groups = parsed_by_bid.get(b_idx) or []
                prepared_groups: list[dict] = []
                batch_verify_items: list[tuple[int, int, str, dict]] = []

                for grp in parsed_groups:
                    el, orig_txt, info = grp["item"]
                    base_para = " ".join((el.text or orig_txt).split()).strip()
                    guarded_edits, rejected_guard = pg.filter_paragraph_edits(
                        base_para, grp["edits"], protected_forms
                    )
                    if rejected_guard and stats is not None:
                        stats["guard_rejected"] = stats.get("guard_rejected", 0) + len(rejected_guard)
                    if not guarded_edits:
                        continue
                    confident_list: list[dict] = []
                    raw_review_list: list[dict] = []
                    for ed in guarded_edits:
                        if pg.classify_edit_confidence(base_para, ed, protected_forms=protected_forms) == "confident":
                            confident_list.append(ed)
                        else:
                            r_idx = len(raw_review_list)
                            raw_review_list.append(ed)
                            batch_verify_items.append((len(prepared_groups), r_idx, base_para, ed))
                    prepared_groups.append({
                        "el": el,
                        "info": info,
                        "base_para": base_para,
                        "confident": confident_list,
                        "raw_review": raw_review_list,
                        "rejected_review": set(),
                    })

                if mode == "full" and verify_review_edits and batch_verify_items:
                    decisions = self._verify_review_edits_batch_with_llm(
                        client,
                        model,
                        [(bp, ed) for _, _, bp, ed in batch_verify_items],
                        no_think=fast_no_think,
                    )
                    for (pg_idx, r_idx, _, _), allowed in zip(batch_verify_items, decisions):
                        if not allowed:
                            prepared_groups[pg_idx]["rejected_review"].add(r_idx)
                            if stats is not None:
                                stats["second_check_rejected"] = stats.get("second_check_rejected", 0) + 1

                batch_applied = 0
                last_fixed_txt = ""
                batch_emitted_any = False
                for pg_item in prepared_groups:
                    el = pg_item["el"]
                    info = pg_item["info"]
                    base_para = pg_item["base_para"]
                    cur_txt = base_para
                    para_changed_confident = False
                    last_reason_conf = ""
                    for ed in pg_item["confident"]:
                        sp_b = str(ed.get("before") or "")
                        sp_a = str(ed.get("after") or "")
                        if not sp_b or cur_txt.count(sp_b) != 1 or sp_b == sp_a:
                            continue
                        next_txt = cur_txt.replace(sp_b, sp_a, 1)
                        reason_s = str(ed.get("reason") or "").strip() or str(ed.get("category") or "Корректура").capitalize()
                        el.text = next_txt
                        para_changed_confident = True
                        last_reason_conf = reason_s
                        batch_emitted_any = True
                        _emit_proofread_card(
                            el_info=info,
                            b_para=cur_txt,
                            a_para=next_txt,
                            span_b=sp_b,
                            span_a=sp_a,
                            category=str(ed.get("category") or "пунктуация"),
                            reason=reason_s,
                            confidence="confident",
                            decision="accepted",
                        )
                        cur_txt = next_txt

                    if para_changed_confident and cur_txt != base_para:
                        batch_applied += 1
                        total_fixed += 1
                        last_fixed_txt = cur_txt
                        applied_map[str(info["p_idx"])] = {
                            "before": base_para,
                            "after": cur_txt,
                            "span_before": base_para,
                            "span_after": cur_txt,
                            "reason": last_reason_conf or "Корректура",
                        }

                    for r_idx, ed in enumerate(pg_item["raw_review"]):
                        if r_idx in pg_item["rejected_review"]:
                            continue
                        sp_b = str(ed.get("before") or "")
                        sp_a = str(ed.get("after") or "")
                        if not sp_b or cur_txt.count(sp_b) != 1 or sp_b == sp_a:
                            continue
                        prop_txt = cur_txt.replace(sp_b, sp_a, 1)
                        reason_s = str(ed.get("reason") or "").strip() or "Проверьте правку"
                        cat_s = str(ed.get("category") or "опечатка")
                        pending_records.append({
                            "p_idx": info["p_idx"],
                            "span_before": sp_b,
                            "span_after": sp_a,
                            "category": cat_s,
                            "reason": reason_s,
                        })
                        if bool(ai_arbiter_enabled) and client is not None:
                            deferred_pending.append({
                                "el": el,
                                "info": info,
                                "base_para": cur_txt,
                                "span_b": sp_b,
                                "span_a": sp_a,
                                "category": cat_s,
                                "reason": reason_s,
                            })
                        else:
                            batch_emitted_any = True
                            if stats is not None:
                                stats["review_pending"] = stats.get("review_pending", 0) + 1
                            _emit_proofread_card(
                                el_info=info,
                                b_para=cur_txt,
                                a_para=prop_txt,
                                span_b=sp_b,
                                span_a=sp_a,
                                category=cat_s,
                                reason=reason_s,
                                confidence="review",
                                decision="pending",
                            )

                if source_path is not None:
                    _save_proofread_ckpt(b_idx)

                guard_delta = (int(stats.get("guard_rejected", 0) or 0) - guard_before) if stats is not None else 0
                if batch_applied or batch_emitted_any or guard_delta > 0:
                    if stats is not None:
                        stats["text_corrected"] = stats.get("text_corrected", 0) + batch_applied
                        stats["paragraphs_fixed"] = stats.get("paragraphs_fixed", 0) + batch_applied
                        self._emit_event({"type": "stats", "stats": dict(stats)})
                    if apply_live and tree is not None and stats is not None and last_fixed_txt:
                        self._emit_preview(
                            f"В работе: корректура ({b_idx}/{total_batches})",
                            tree,
                            stats,
                            highlight_text=last_fixed_txt,
                        )

                if progress_range is not None:
                    p0, p1 = progress_range
                    self._progress(p0 + (p1 - p0) * (b_idx / max(total_batches, 1)))

        if deferred_pending:
            # Финальный чекпоинт должен содержать только ещё не решённые правки,
            # а не все исходные pending-записи до арбитража.
            if bool(ai_arbiter_enabled) and client is not None:
                pending_records = []
            thresh = max(0, int(arbiter_threshold or 0))
            if bool(ai_arbiter_enabled) and client is not None and len(deferred_pending) > thresh:
                decisions = self._arbitrate_pending_edits_with_llm(
                    client,
                    model,
                    deferred_pending,
                    batch_size=45,
                    no_think=True,
                )
            else:
                decisions = [("review", str(it.get("reason") or "")) for it in deferred_pending]

            arb_acc = 0
            arb_rej = 0
            arb_rev = 0
            last_arb_txt = ""
            for dp, (dec, arb_reason) in zip(deferred_pending, decisions):
                el = dp["el"]
                info = dp["info"]
                sp_b = dp["span_b"]
                sp_a = dp["span_a"]
                cat_s = dp["category"]
                reason_s = str(arb_reason or dp["reason"] or "Проверьте правку")
                cur_para = " ".join((el.text or "").split()).strip()
                if dec == "accept" and sp_b and cur_para.count(sp_b) == 1 and sp_b != sp_a:
                    next_txt = cur_para.replace(sp_b, sp_a, 1)
                    el.text = next_txt
                    applied_map[str(info["p_idx"])] = {
                        "before": cur_para,
                        "after": next_txt,
                        "span_before": sp_b,
                        "span_after": sp_a,
                        "reason": reason_s,
                    }
                    arb_acc += 1
                    total_fixed += 1
                    last_arb_txt = next_txt
                    if stats is not None:
                        stats["text_corrected"] = stats.get("text_corrected", 0) + 1
                        stats["paragraphs_fixed"] = stats.get("paragraphs_fixed", 0) + 1
                        stats["arbiter_accepted"] = stats.get("arbiter_accepted", 0) + 1
                    _emit_proofread_card(
                        el_info=info,
                        b_para=cur_para,
                        a_para=next_txt,
                        span_b=sp_b,
                        span_a=sp_a,
                        category=cat_s,
                        reason=reason_s,
                        confidence="confident",
                        decision="accepted",
                    )
                elif dec == "reject":
                    arb_rej += 1
                    if stats is not None:
                        stats["arbiter_rejected"] = stats.get("arbiter_rejected", 0) + 1
                else:
                    if not sp_b or cur_para.count(sp_b) != 1 or sp_b == sp_a:
                        continue
                    prop_txt = cur_para.replace(sp_b, sp_a, 1)
                    arb_rev += 1
                    pending_records.append({
                        "p_idx": info["p_idx"],
                        "span_before": sp_b,
                        "span_after": sp_a,
                        "category": cat_s,
                        "reason": reason_s,
                    })
                    if stats is not None:
                        stats["review_pending"] = stats.get("review_pending", 0) + 1
                    _emit_proofread_card(
                        el_info=info,
                        b_para=cur_para,
                        a_para=prop_txt,
                        span_b=sp_b,
                        span_a=sp_a,
                        category=cat_s,
                        reason=reason_s,
                        confidence="review",
                        decision="pending",
                    )

            if len(deferred_pending) > thresh and bool(ai_arbiter_enabled) and client is not None:
                self.info(
                    f"ИИ-арбитр разобрал спорных правок: {len(deferred_pending)} "
                    f"(принято: {arb_acc}, отклонено: {arb_rej}, осталось: {arb_rev})"
                )
            if stats is not None and (arb_acc or arb_rej or arb_rev):
                self._emit_event({"type": "stats", "stats": dict(stats)})
            if apply_live and tree is not None and stats is not None and last_arb_txt:
                self._emit_preview("В работе: ИИ-арбитр", tree, stats, highlight_text=last_arb_txt)

        if source_path is not None:
            # Standalone proofread_text завершён и очищает свой чекпоинт.
            # Pipeline сразу восстанавливает финальный payload из памяти, чтобы
            # прогресс не потерялся при последующей ошибке записи книги.
            _save_proofread_ckpt(total_batches)
            clear_proofread_checkpoint(source_path, checkpoint_dir=checkpoint_dir, preset_sig=preset_sig)
        if total_fixed:
            self.info(f"ИИ-корректура: автоматически исправлено абзацев ({total_fixed})")
        if stats is not None and stats.get("review_pending", 0):
            self.info(f"Требуют проверки пользователем: {stats['review_pending']}")
        return total_fixed

    def deterministic_pass(self, root, stats: dict, *, progress_range: tuple[float, float] | None = (0.02, 0.30)):
        """Детерминированная очистка структуры с настраиваемым диапазоном прогресса."""
        p0, p1 = progress_range or (0.02, 0.30)
        self._check_stop()
        stats["paragraphs_fixed"] += self.unwrap_nested_p(root)
        self._progress(p0 + (p1 - p0) * 0.45)
        stats["paragraphs_fixed"] += self.wrap_orphan_text(root)
        self._check_stop()
        stats["paragraphs_fixed"] += self.split_paragraphs(root)
        self._progress(p0 + (p1 - p0) * 0.80)
        stats["empty_removed"] = self.remove_empty_paragraphs(root)
        stats["paragraphs_fixed"] += stats["empty_removed"]
        stats["paragraphs_fixed"] += self.collapse_empty_lines(root)
        self._check_stop()
        stats["broken_links_removed"] = self.fix_broken_links(root)
        stats["paragraphs_fixed"] += self.fix_footnotes(root)
        if progress_range is not None:
            self._progress(p1)

    def _run_pipeline(
        self,
        path: Path,
        tree,
        source_enc: str,
        *,
        fix_encoding,
        fix_structure,
        fix_typography=True,
        ai_metadata,
        ai_headings,
        ai_ocr,
        ai_proofread=False,
        use_ai,
        base_url,
        api_key="",
        model,
        save_mode,
        timeout: float = 120.0,
        batch_size: int = 25,
        fast_no_think: bool = True,
        proofread_mode: str = "smart",
        checkpoint_dir: Path | None = None,
        custom_dictionary: list[str] | None = None,
        verify_review_edits: bool = True,
        ai_arbiter_enabled: bool = True,
        concurrency: int = 1,
        library_dir: Path | str | None = None,
        backup_source: bool = True,
        provider_id: str = "",
        model_pricing: dict | None = None,
    ) -> dict:
        eff_pid = str(provider_id or "").strip().lower() or aip.infer_provider_from_url(base_url)
        self._active_base_url = str(base_url or "").strip()
        self._active_provider_id = eff_pid
        eff_pricing = (
            model_pricing
            if isinstance(model_pricing, dict)
            else aip.resolve_model_pricing(eff_pid, model, base_url=base_url)
        )
        self.reset_usage_tracking(eff_pricing, model=model, provider_id=eff_pid)
        t_pipeline_start = time.monotonic()

        stats = {
            "path": str(path),
            "name": path.name,
            "status": "running",
            "error": None,
            "encoding_in": source_enc,
            "paragraphs_fixed": 0,
            "headings_found": 0,
            "ocr_merged": 0,
            "broken_links_removed": 0,
            "empty_removed": 0,
            "metadata_restored": 0,
            "typography_fixed": 0,
            "text_corrected": 0,
            "fixed_path": None,
            "invalid_path": None,
            "xsd_report_path": None,
            "xsd_errors": [],
            "xsd_valid": False,
            "xsd_fixed": False,
            "book_dir": None,
            "backup_path": None,
            "book_title": "",
            "book_author": "",
            "converted_from": None,
            "tree": [],
            "preview_lines": [],
            "original_xml": "",
            "result_xml": "",
            "used_ai": False,
            "ai_model_used": "",
            "ai_provider_id": eff_pid,
            "proofread_mode": str(proofread_mode or ""),
            "fast_no_think": bool(fast_no_think),
            "save_mode": str(save_mode or ""),
            "elapsed_sec": 0.0,
            "finished_at": 0.0,
            "ai_usage": self.get_usage_snapshot(),
        }
        self.server_ok = None
        self.auth_error = False
        try:
            self._progress(0.02)
            self._emit_event({"type": "stage", "stage_id": "encoding", "state": "active", "detail": source_enc})
            if self._on_preview:
                try:
                    orig_xml = etree.tostring(
                        tree, encoding="utf-8", xml_declaration=True, pretty_print=True
                    ).decode("utf-8")
                    stats["original_xml"] = XML_DECL_RE.sub(
                        '<?xml version="1.0" encoding="utf-8"?>', orig_xml, count=1
                    )
                except Exception:
                    pass

            root = tree.getroot()
            self.extract_binaries(root)
            self._emit_event({"type": "stage", "stage_id": "encoding", "state": "done"})

            if fix_structure or fix_typography:
                self._emit_event({"type": "stage", "stage_id": "structure", "state": "active"})
                if fix_structure:
                    self.deterministic_pass(
                        root,
                        stats,
                        progress_range=(0.02, 0.05) if ai_proofread else (0.02, 0.30),
                    )
                    normalize_fb2_sections(root)
                    if stats["paragraphs_fixed"] > 0:
                        self._emit_event({
                            "type": "edit",
                            "kind": "structure",
                            "summary": f"Очищена структура: исправлено блоков ({stats['paragraphs_fixed']})",
                            "before": "Вложенные абзацы, разрывы <br/>, пустые строки или сноски без <p>",
                            "after": f"Нормализована разметка: {stats['paragraphs_fixed']} исправлений",
                            "search_text": "",
                            "chapter": "Структура",
                            "p_idx": None,
                            "context_before": "",
                            "context_after": "",
                            "revertible": False,
                        })
                if fix_typography:
                    self.fix_typography_pass(root, stats)
                self._emit_event({"type": "stats", "stats": dict(stats)})
                self._emit_preview("В работе: очистка структуры и типографики", tree, stats)
                self._emit_event({"type": "stage", "stage_id": "structure", "state": "done"})
            else:
                self._emit_event({"type": "stage", "stage_id": "structure", "state": "skipped"})
            self._progress(0.06 if ai_proofread else 0.35)

            client = None
            ai_alive = bool(use_ai and model.strip())
            if use_ai and not ai_alive:
                self.warn("ИИ включён, но модель не выбрана — работаю в режиме базовой очистки")
            if ai_alive:
                try:
                    client = self.make_client(base_url, api_key=api_key, timeout=timeout, provider_id=eff_pid)
                    try:
                        models = self.list_models(client)
                    except Exception as lm_exc:
                        lm_kind, _ = core.classify_api_error(lm_exc)
                        if lm_kind in ("auth", "connection"):
                            raise
                        if eff_pid in ("google", "openrouter", "custom"):
                            try:
                                cat = aip.fetch_provider_models(eff_pid, base_url, api_key, timeout=min(float(timeout or 15.0), 15.0))
                                models = [c["id"] for c in cat if c.get("id")]
                            except Exception as fb_exc:
                                fb_kind, _ = core.classify_api_error(fb_exc)
                                if fb_kind in ("auth", "connection"):
                                    raise
                                models = []
                        else:
                            raise
                    self.server_ok = True
                    stats["used_ai"] = True
                    stats["ai_model_used"] = model
                    if models and model not in models:
                        self.warn(f"Модели '{model}' нет в списке сервера — пробую как есть")
                except core.StopRequested:
                    raise
                except Exception as e:
                    ai_alive = False
                    self.server_ok = False
                    kind, msg = core.classify_api_error(e)
                    if kind == "auth":
                        self.auth_error = True
                        self.error(f"{msg} — перехожу в режим lxml")
                        self._emit_event({"type": "ai_degraded", "reason": "auth", "message": msg})
                    else:
                        self.warn(f"Сервер недоступен — только режим lxml ({e})")
                        self._emit_event({"type": "ai_degraded", "reason": "offline", "message": f"Сервер ИИ не ответил: {e}"})

            if ai_alive and client is not None:
                try:
                    if ai_metadata:
                        self._emit_event({"type": "stage", "stage_id": "metadata", "state": "active"})
                        stats["metadata_restored"] += self.restore_metadata(root, client, model, fast_no_think=fast_no_think)
                        self._emit_event({"type": "stats", "stats": dict(stats)})
                        self._emit_preview("В работе: метаданные", tree, stats)
                        self._emit_event({"type": "stage", "stage_id": "metadata", "state": "done"})
                        self._progress(0.08 if ai_proofread else 0.48)
                    else:
                        self._emit_event({"type": "stage", "stage_id": "metadata", "state": "skipped"})

                    if ai_headings:
                        self._emit_event({"type": "stage", "stage_id": "headings", "state": "active"})
                        self.detect_headings(
                            root,
                            client,
                            model,
                            apply_live=True,
                            tree=tree,
                            stats=stats,
                            progress_range=(0.08, 0.12) if ai_proofread else (0.48, 0.74),
                            batch_size=batch_size,
                            fast_no_think=fast_no_think,
                        )
                        self._emit_event({"type": "stage", "stage_id": "headings", "state": "done"})
                    else:
                        self._emit_event({"type": "stage", "stage_id": "headings", "state": "skipped"})

                    if ai_ocr:
                        self._emit_event({"type": "stage", "stage_id": "ocr", "state": "active"})
                        self.merge_ocr_pairs(
                            root,
                            client,
                            model,
                            apply_live=True,
                            tree=tree,
                            stats=stats,
                            progress_range=(0.12, 0.15) if ai_proofread else (0.74, 0.94),
                            batch_size=batch_size,
                            fast_no_think=fast_no_think,
                        )
                        self._emit_event({"type": "stage", "stage_id": "ocr", "state": "done"})
                    else:
                        self._emit_event({"type": "stage", "stage_id": "ocr", "state": "skipped"})

                    if ai_proofread:
                        self._emit_event({"type": "stage", "stage_id": "proofread", "state": "active"})
                        self.proofread_text(
                            root,
                            client,
                            model,
                            apply_live=True,
                            tree=tree,
                            stats=stats,
                            progress_range=(0.15, 0.98),
                            batch_size=batch_size,
                            proofread_mode=proofread_mode,
                            fast_no_think=fast_no_think,
                            source_path=path,
                            checkpoint_dir=checkpoint_dir,
                            user_dictionary=custom_dictionary,
                            verify_review_edits=verify_review_edits,
                            ai_arbiter_enabled=ai_arbiter_enabled,
                            concurrency=concurrency,
                        )
                        _final_ckpt = getattr(self, "_proofread_checkpoint_payload", None)
                        if isinstance(_final_ckpt, dict) and _final_ckpt:
                            save_proofread_checkpoint(
                                path,
                                copy.deepcopy(_final_ckpt),
                                checkpoint_dir=checkpoint_dir,
                                preset_sig=str(_final_ckpt.get("preset_sig") or "") or None,
                            )
                        self._emit_event({"type": "stage", "stage_id": "proofread", "state": "done"})
                    else:
                        self._emit_event({"type": "stage", "stage_id": "proofread", "state": "skipped"})
                except core.AuthFailed as e:
                    self.server_ok = False
                    self.auth_error = True
                    self.error(f"{e} — завершаю в режиме lxml")
                    self._emit_event({"type": "ai_degraded", "reason": "auth", "message": str(e)})
                except core.ServerUnavailable as e:
                    self.server_ok = False
                    self.warn(f"Связь с ИИ потеряна — завершаю в режиме lxml ({e})")
                    self._emit_event({"type": "ai_degraded", "reason": "offline", "message": f"Связь с ИИ прервалась (проверьте таймаут): {e}"})
            else:
                for sid in ("metadata", "headings", "ocr", "proofread"):
                    self._emit_event({"type": "stage", "stage_id": sid, "state": "skipped"})

            self._emit_event({"type": "stage", "stage_id": "save", "state": "active"})
            normalize_fb2_sections(root)
            self.restore_binaries()
            xml_text = etree.tostring(
                tree, encoding="utf-8", xml_declaration=True, pretty_print=True
            ).decode("utf-8")
            xml_text = XML_DECL_RE.sub('<?xml version="1.0" encoding="utf-8"?>', xml_text, count=1)
            if not xml_text.startswith("<?xml"):
                xml_text = '<?xml version="1.0" encoding="utf-8"?>\n' + xml_text
            meta_final = pv.extract_metadata(root)
            final_title = str(meta_final.get("title") or "").strip()
            final_author = " ".join(
                p for p in (meta_final.get("first_name"), meta_final.get("last_name")) if p
            ).strip()
            stats["book_title"] = final_title
            stats["book_author"] = final_author

            suffix = path.suffix.lower()
            stem = path.stem[:-4] if path.name.lower().endswith(".fb2.zip") else path.stem
            if save_mode == "library":
                lib_root = Path(library_dir) if library_dir else lib_store.get_default_library_output_dir()
                book_dir, out_path, bak_path = lib_store.resolve_library_book_paths(
                    lib_root,
                    author=final_author,
                    title=final_title,
                    source_path=path,
                )
                book_dir.mkdir(parents=True, exist_ok=True)
                if backup_source:
                    created_bak = lib_store.ensure_source_backup(path, bak_path)
                    if created_bak is not None:
                        stats["backup_path"] = str(created_bak)
                stats["book_dir"] = str(book_dir)
            elif save_mode == "overwrite":
                if suffix in FB2_EXTS:
                    bak = path.with_name(path.name + ".bak")
                    shutil.copy2(path, bak)
                    stats["backup_path"] = str(bak)
                    out_path = path
                else:
                    self.warn("Не-FB2 источник нельзя перезаписать — сохраняю рядом как .fb2")
                    out_path = path.with_name(f"{stem}_fixed.fb2")
                stats["book_dir"] = str(out_path.parent)
            else:
                out_path = path.with_name(f"{stem}_fixed.fb2")
                stats["book_dir"] = str(out_path.parent)

            save_result = fbs.write_fb2_file(
                xml_text,
                out_path,
                fallback_title=final_title or stem,
            )
            xml_text = save_result.xml_text or xml_text
            try:
                final_root = fbs.parse_xml_text(xml_text)
            except Exception:
                final_root = root
            if not final_title:
                meta_after = pv.extract_metadata(final_root)
                final_title = str(meta_after.get("title") or "").strip()
                if final_title:
                    stats["book_title"] = final_title
            stats["tree"] = self.build_structure(final_root)
            stats["preview_lines"] = xml_text.splitlines()[:150]
            stats["result_xml"] = xml_text
            stats["xsd_valid"] = bool(save_result.valid)
            stats["xsd_fixed"] = bool(save_result.fixed)
            stats["xsd_errors"] = list(save_result.errors)
            if save_result.ok:
                stats["fixed_path"] = str(save_result.path or out_path)
                stats["invalid_path"] = None
                stats["xsd_report_path"] = None
                clear_proofread_checkpoint(path, checkpoint_dir=checkpoint_dir)
                self._emit_event({"type": "stage", "stage_id": "save", "state": "done"})
                self._progress(1.0)
                stats["status"] = "done"
                self._emit_preview("Готово", tree, stats)
                usage_final = self.get_usage_snapshot()
                stats["ai_usage"] = usage_final
                if int(usage_final.get("reasoning_tokens") or 0) > 0:
                    self.info(
                        f"Итого по книге: токены рассуждений — {int(usage_final['reasoning_tokens'])} (ответа: {int(usage_final.get('completion_tokens') or 0)})",
                        detail=f"Промпт: {int(usage_final.get('prompt_tokens') or 0)}, кэш: {int(usage_final.get('cached_tokens') or 0)}",
                    )
                self.info(f"Файл обработан → {(save_result.path or out_path).name}")
            else:
                stats["fixed_path"] = None
                stats["invalid_path"] = str(save_result.path) if save_result.path else None
                stats["xsd_report_path"] = str(save_result.report_path) if save_result.report_path else None
                stats["status"] = "error"
                stats["error"] = save_result.message
                self.error(
                    save_result.message,
                    detail=(
                        "Ошибки XSD: " + " | ".join(list(save_result.errors)[:5])
                        + (f"; отчёт: {save_result.report_path}" if save_result.report_path else "")
                    ),
                )
                self._emit_preview("Требуется проверка структуры", tree, stats)
        except core.StopRequested:
            stats["status"] = "stopped"
            self.warn("Обработка остановлена по запросу пользователя")
        except Exception as e:
            stats["status"] = "error"
            stats["error"] = f"{type(e).__name__}: {e}"
            self.error(f"Ошибка при обработке {path.name}: {stats['error']}")
        finally:
            stats["ai_usage"] = self.get_usage_snapshot()
            stats["elapsed_sec"] = round(max(0.0, time.monotonic() - t_pipeline_start), 1)
            stats["finished_at"] = time.time()
            stats["ai_provider_id"] = eff_pid if stats.get("used_ai") else ""
            stats["proofread_mode"] = str(proofread_mode or "") if (ai_proofread and stats.get("used_ai")) else ""
            stats["fast_no_think"] = bool(fast_no_think)
            stats["save_mode"] = str(save_mode or "")
            if getattr(self, "_bin_holders", None):
                try:
                    self.restore_binaries()
                except Exception:
                    pass
        return stats

    def process_file(
        self,
        path,
        *,
        fix_encoding: bool = True,
        fix_structure: bool = True,
        fix_typography: bool = True,
        ai_metadata: bool = True,
        ai_headings: bool = True,
        ai_ocr: bool = True,
        ai_proofread: bool = False,
        use_ai: bool = False,
        base_url: str = "",
        api_key: str = "",
        model: str = "",
        save_mode: str = "sidecar",
        timeout: float = 120.0,
        batch_size: int = 25,
        fast_no_think: bool = True,
        proofread_mode: str = "smart",
        checkpoint_dir: Path | None = None,
        custom_dictionary: list[str] | None = None,
        verify_review_edits: bool = True,
        ai_arbiter_enabled: bool = True,
        concurrency: int = 1,
        library_dir: Path | str | None = None,
        backup_source: bool = True,
        provider_id: str = "",
        model_pricing: dict | None = None,
    ) -> dict:
        path = Path(path)
        suffix = path.suffix.lower()
        if suffix not in ALL_EXTS:
            raise ValueError(f"Неподдерживаемый формат «{suffix or 'без расширения'}»")

        if suffix in FB2_EXTS:
            try:
                tree, source_enc = self.load_and_clean(path, fix_encoding=fix_encoding)
            except core.StopRequested:
                raise
            except Exception as e:
                return {
                    "path": str(path),
                    "name": path.name,
                    "status": "error",
                    "error": f"{type(e).__name__}: {e}",
                    "encoding_in": "",
                    "paragraphs_fixed": 0,
                    "headings_found": 0,
                    "ocr_merged": 0,
                    "broken_links_removed": 0,
                    "empty_removed": 0,
                    "metadata_restored": 0,
                    "typography_fixed": 0,
                    "text_corrected": 0,
                    "fixed_path": None,
                    "backup_path": None,
                    "converted_from": None,
                    "tree": [],
                    "preview_lines": [],
                    "original_xml": "",
                    "result_xml": "",
                    "used_ai": False,
                    "ai_model_used": "",
                }
        else:
            raw = path.read_bytes()
            fb2_text = convert_to_fb2_v2(raw, path.name)
            parser = etree.XMLParser(recover=True, remove_blank_text=False, resolve_entities=False)
            root = etree.parse(core.io.BytesIO(fb2_text.encode("utf-8")), parser).getroot()
            if root is None:
                raise ValueError(f"Не удалось сконвертировать {path.name} в FB2")
            tree, source_enc = root.getroottree(), "(импорт)"

        stats = self._run_pipeline(
            path,
            tree,
            source_enc,
            fix_encoding=fix_encoding,
            fix_structure=fix_structure,
            fix_typography=fix_typography,
            ai_metadata=ai_metadata,
            ai_headings=ai_headings,
            ai_ocr=ai_ocr,
            ai_proofread=ai_proofread,
            use_ai=use_ai,
            base_url=base_url,
            api_key=api_key,
            model=model,
            save_mode=save_mode,
            timeout=timeout,
            batch_size=batch_size,
            fast_no_think=fast_no_think,
            proofread_mode=proofread_mode,
            checkpoint_dir=checkpoint_dir,
            custom_dictionary=custom_dictionary,
            verify_review_edits=verify_review_edits,
            ai_arbiter_enabled=ai_arbiter_enabled,
            concurrency=concurrency,
            library_dir=library_dir,
            backup_source=backup_source,
            provider_id=provider_id,
            model_pricing=model_pricing,
        )
        if suffix not in FB2_EXTS:
            stats["converted_from"] = suffix
        return stats


# ---------------------------------------------------------------------------
# HTML-рендер книги и обложки для WebView2
# ---------------------------------------------------------------------------

def _lname(tag) -> str:
    return tag.split("}")[-1].lower() if isinstance(tag, str) else ""


def extract_cover_data_url(root: etree._Element | None) -> str | None:
    """Извлекает обложку книги из <coverpage>/<binary> как data-URL для <img>."""
    if root is None:
        return None
    target_id = ""
    cp = pv._find_first_local(root, "coverpage")
    if cp is not None:
        for el in cp.iter():
            if _lname(el.tag) == "image":
                href = el.get(L_HREF) or el.get("href") or ""
                if href:
                    target_id = href.lstrip("#")
                    break

    binaries = [el for el in root.iter() if _lname(el.tag) == "binary"]
    chosen = None
    for b in binaries:
        bid = (b.get("id") or "").strip()
        if target_id and bid == target_id:
            chosen = b
            break
    if chosen is None and binaries:
        for b in binaries:
            ct = (b.get("content-type") or "").lower()
            if ct.startswith("image/"):
                chosen = b
                break
    if chosen is None:
        return None

    b64 = re.sub(r"\s+", "", "".join(chosen.itertext()))
    if not b64 or b64.startswith(pv.BINARY_PLACEHOLDER_PREFIX):
        return None
    mime = (chosen.get("content-type") or "image/jpeg").strip()
    if not mime.startswith("image/"):
        mime = "image/jpeg"
    return f"data:{mime};base64,{b64}"


def _render_inline_html(el: etree._Element) -> str:
    parts: list[str] = []
    if el.text:
        parts.append(html.escape(el.text))
    for ch in el:
        tag = _lname(ch.tag)
        inner = _render_inline_html(ch)
        if tag in ("strong", "b"):
            parts.append(f"<strong>{inner}</strong>")
        elif tag in ("emphasis", "i"):
            parts.append(f"<em>{inner}</em>")
        elif tag == "code":
            parts.append(f"<code>{inner}</code>")
        elif tag == "a":
            parts.append(f'<span class="book-link">{inner}</span>')
        elif tag == "image":
            href = (ch.get(L_HREF) or ch.get("href") or "иллюстрация").lstrip("#")
            parts.append(f'<span class="img-chip">[{html.escape(href)}]</span>')
        else:
            parts.append(inner)
        if isinstance(ch.tail, str) and ch.tail:
            parts.append(html.escape(ch.tail))
    return "".join(parts)


def _walk_html(
    container: etree._Element,
    chunks: list[str],
    depth: int = 0,
    editable_map: dict[int, int] | None = None,
) -> None:
    for ch in container:
        tag = _lname(ch.tag)
        if tag == "section":
            _walk_html(ch, chunks, depth + 1, editable_map)
        elif tag == "title":
            h_lvl = "h2" if depth <= 1 else ("h3" if depth == 2 else "h4")
            ps = [p for p in ch if _lname(p.tag) == "p"]
            items = ps if ps else [ch]
            for item in items:
                raw_txt = " ".join("".join(item.itertext()).split())
                if raw_txt:
                    ds = html.escape(raw_txt[:55], quote=True)
                    chunks.append(f'<{h_lvl} class="book-h" data-search="{ds}">{html.escape(raw_txt)}</{h_lvl}>')
        elif tag == "subtitle":
            raw_txt = " ".join("".join(ch.itertext()).split())
            if raw_txt:
                ds = html.escape(raw_txt[:55], quote=True)
                chunks.append(f'<h4 class="book-sub" data-search="{ds}">{html.escape(raw_txt)}</h4>')
        elif tag in ("epigraph", "cite"):
            inner_p = []
            for sub in ch:
                if _lname(sub.tag) in ("p", "text-author"):
                    txt = " ".join("".join(sub.itertext()).split())
                    if txt:
                        p_idx = editable_map.get(sub) if editable_map and _lname(sub.tag) == "p" else None
                        p_attr = f' data-p-idx="{p_idx}" class="cmp-editable"' if p_idx is not None else ""
                        inner_p.append(f"<p{p_attr}>{html.escape(txt)}</p>")
            if inner_p:
                chunks.append(f'<blockquote class="book-quote">{"".join(inner_p)}</blockquote>')
        elif tag == "poem":
            lines = []
            for stz in ch:
                if _lname(stz.tag) == "stanza":
                    st_lines = []
                    for v in stz:
                        if _lname(v.tag) == "v":
                            t = " ".join("".join(v.itertext()).split())
                            if t:
                                st_lines.append(html.escape(t))
                    if st_lines:
                        lines.append("<br>".join(st_lines))
            if lines:
                chunks.append(f'<div class="book-poem">{"<div class=stanza-gap></div>".join(lines)}</div>')
        elif tag == "p":
            raw_txt = " ".join("".join(ch.itertext()).split())
            ds = html.escape(raw_txt[:55], quote=True)
            p_idx = editable_map.get(ch) if editable_map else None
            p_attr = f' data-p-idx="{p_idx}"' if p_idx is not None else ""
            cls = "book-p cmp-editable" if p_idx is not None else "book-p"
            chunks.append(f'<p class="{cls}"{p_attr} data-search="{ds}">{_render_inline_html(ch)}</p>')
        elif tag == "empty-line":
            chunks.append('<div class="book-spacer"></div>')
        elif tag == "image":
            href = (ch.get(L_HREF) or ch.get("href") or "иллюстрация").lstrip("#")
            chunks.append(f'<div class="book-img-placeholder">Иллюстрация: {html.escape(href)}</div>')
        elif tag == "note":
            nid = (ch.get("id") or "").strip()
            chunks.append('<div class="book-note">')
            if nid:
                chunks.append(f'<span class="note-id">[{html.escape(nid)}]</span> ')
            _walk_html(ch, chunks, depth, editable_map)
            chunks.append("</div>")


def render_fb2_html(root: etree._Element | None) -> str:
    """Рендерит дерево FB2 в безопасный HTML для читалки WebView2."""
    if root is None:
        return '<p class="book-muted">Невозможно отобразить предпросмотр: XML пуст или повреждён.</p>'

    editable_map = {p: idx for idx, p in enumerate(iter_editable_paragraphs(root))}
    chunks: list[str] = []
    meta = pv.extract_metadata(root)
    cover_url = extract_cover_data_url(root)
    author_full = " ".join(p for p in (meta["first_name"], meta["last_name"]) if p).strip()

    if cover_url or meta["title"] or author_full or meta["annotation"]:
        chunks.append('<header class="book-header">')
        if cover_url:
            chunks.append(f'<img class="book-cover" src="{cover_url}" alt="Обложка">')
        chunks.append('<div class="book-header-meta">')
        if meta["title"]:
            ds = html.escape(meta["title"][:55], quote=True)
            chunks.append(f'<h1 class="book-title" data-search="{ds}">{html.escape(meta["title"])}</h1>')
        if author_full:
            ds = html.escape(author_full[:55], quote=True)
            chunks.append(f'<div class="book-author" data-search="{ds}">{html.escape(author_full)}</div>')
        if meta["annotation"]:
            ds = html.escape(meta["annotation"][:50], quote=True)
            chunks.append(
                f'<div class="book-annotation" data-search="{ds}">{html.escape(meta["annotation"])}</div>'
            )
        chunks.append("</div></header>")

    bodies = [el for el in root if _lname(el.tag) == "body"]
    if not bodies:
        bodies = [el for el in root.iter() if _lname(el.tag) == "body"]

    for idx, body in enumerate(bodies):
        bname = (body.get("name") or "").strip().lower()
        if bname == "notes" or idx > 0:
            chunks.append('<h3 class="book-notes-hdr">Примечания и сноски</h3>')
        _walk_html(body, chunks, depth=0, editable_map=editable_map)

    if not chunks:
        return '<p class="book-muted">В книге пока нет содержимого в &lt;body&gt;.</p>'
    return "\n".join(chunks)


def _extract_compare_blocks(
    root: etree._Element | None,
    editable_map: dict,
) -> list[tuple[str, str, int | None]]:
    """Извлекает линейную последовательность блоков (kind, text, editable_p_idx) для сравнения До/После."""
    if root is None:
        return []
    blocks: list[tuple[str, str, int | None]] = []
    meta = pv.extract_metadata(root)
    ti = root.find(f".//{F}title-info")
    mid = ""
    if ti is not None:
        au = ti.find(f"{F}author")
        if au is not None:
            mid = (au.findtext(f"{F}middle-name") or "").strip()
    author_full = " ".join(p for p in (meta["first_name"], mid, meta["last_name"]) if p).strip()
    if meta["title"]:
        blocks.append(("h-title", meta["title"], None))
    if author_full:
        blocks.append(("sub", author_full, None))
    if meta["annotation"]:
        blocks.append(("quote", meta["annotation"], None))

    def walk_cmp(container: etree._Element) -> None:
        for ch in container:
            tag = _lname(ch.tag)
            if tag == "section":
                walk_cmp(ch)
            elif tag == "title":
                ps = [p for p in ch if _lname(p.tag) == "p"]
                for item in (ps if ps else [ch]):
                    txt = " ".join("".join(item.itertext()).split())
                    if txt:
                        blocks.append(("h", txt, None))
            elif tag == "subtitle":
                txt = " ".join("".join(ch.itertext()).split())
                if txt:
                    blocks.append(("sub", txt, None))
            elif tag in ("epigraph", "cite"):
                for sub in ch:
                    if _lname(sub.tag) in ("p", "text-author"):
                        txt = " ".join("".join(sub.itertext()).split())
                        if txt:
                            blocks.append(("quote", txt, editable_map.get(sub)))
            elif tag == "poem":
                lines = []
                for v in ch.iter():
                    if _lname(v.tag) == "v":
                        t = " ".join("".join(v.itertext()).split())
                        if t:
                            lines.append(t)
                if lines:
                    blocks.append(("poem", " / ".join(lines), None))
            elif tag == "p":
                txt = " ".join("".join(ch.itertext()).split())
                if txt:
                    blocks.append(("p", txt, editable_map.get(ch)))
            elif tag == "note":
                nid = (ch.get("id") or "").strip()
                ntxt = " ".join("".join(ch.itertext()).split())
                if ntxt:
                    lbl = f"[{nid}] {ntxt}" if nid else ntxt
                    blocks.append(("note", lbl, None))

    bodies = [el for el in root if _lname(el.tag) == "body"]
    if not bodies:
        bodies = [el for el in root.iter() if _lname(el.tag) == "body"]
    for b in bodies:
        walk_cmp(b)
    return blocks


def _plural_paragraphs_ru(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return "абзац"
    if 2 <= (n % 10) <= 4 and not (12 <= (n % 100) <= 14):
        return "абзаца"
    return "абзацев"


def build_book_compare_html(
    orig_root: etree._Element | None,
    curr_root: etree._Element | None,
    *,
    live_light: bool = False,
) -> dict:
    """Строит синхронное построчное сравнение «Старая книга (До) / Новая книга (После)»."""
    if curr_root is None:
        return {"html": "", "changed_count": 0, "total_rows": 0, "is_light": False}
    if orig_root is None:
        orig_root = curr_root

    editable_map = {p: idx for idx, p in enumerate(iter_editable_paragraphs(curr_root))}
    orig_blocks = _extract_compare_blocks(orig_root, {})
    curr_blocks = _extract_compare_blocks(curr_root, editable_map)

    orig_texts = [b[1] for b in orig_blocks]
    curr_texts = [b[1] for b in curr_blocks]
    sm = difflib.SequenceMatcher(None, orig_texts, curr_texts, autojunk=False)

    aligned: list[tuple[tuple[str, str, int | None] | None, tuple[str, str, int | None] | None]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                aligned.append((orig_blocks[i1 + k], curr_blocks[j1 + k]))
        elif tag == "replace":
            di, dj = i2 - i1, j2 - j1
            pair_n = min(di, dj)
            for k in range(pair_n):
                aligned.append((orig_blocks[i1 + k], curr_blocks[j1 + k]))
            for k in range(pair_n, di):
                aligned.append((orig_blocks[i1 + k], None))
            for k in range(pair_n, dj):
                aligned.append((None, curr_blocks[j1 + k]))
        elif tag == "delete":
            for k in range(i1, i2):
                aligned.append((orig_blocks[k], None))
        elif tag == "insert":
            for k in range(j1, j2):
                aligned.append((None, curr_blocks[k]))

    n_rows = len(aligned)
    changed_flags = []
    for old_b, new_b in aligned:
        if old_b is None or new_b is None:
            changed_flags.append(True)
        elif old_b[0] != new_b[0] or old_b[1] != new_b[1]:
            changed_flags.append(True)
        else:
            changed_flags.append(False)

    changed_indices = [idx for idx, fl in enumerate(changed_flags) if fl]
    changed_count = len(changed_indices)

    context_flags = [False] * n_rows
    for ci in changed_indices:
        for nb in range(max(0, ci - 2), min(n_rows, ci + 3)):
            if not changed_flags[nb]:
                context_flags[nb] = True

    is_light = bool(live_light and n_rows > 400 and changed_count > 0)
    out: list[str] = []
    chg_seq = 0
    hidden_run = 0

    def _flush_gap(always_show: bool) -> None:
        nonlocal hidden_run
        if hidden_run > 0:
            cls = "cmp-gap is-live-gap" if always_show else "cmp-gap"
            out.append(
                f'<div class="{cls}" title="Нажмите, чтобы показать всю книгу">'
                f'··· {hidden_run} {_plural_paragraphs_ru(hidden_run)} без изменений ···</div>'
            )
            hidden_run = 0

    def _cell_cls(kind: str) -> str:
        if kind in ("h", "h-title"):
            return "cmp-k-h"
        if kind == "sub":
            return "cmp-k-sub"
        if kind == "quote":
            return "cmp-k-quote"
        if kind == "poem":
            return "cmp-k-poem"
        if kind == "note":
            return "cmp-k-note"
        return "cmp-k-p"

    for row_idx, (old_b, new_b) in enumerate(aligned):
        is_chg = changed_flags[row_idx]
        is_ctx = context_flags[row_idx]
        if not is_chg and not is_ctx:
            hidden_run += 1
            if is_light:
                continue
        else:
            _flush_gap(always_show=is_light)

        # Полный пропуск только для is_light (когда отфильтрованы unchanged без контекста)
        if old_b is not None and new_b is not None:
            o_kind, o_txt, _ = old_b
            n_kind, n_txt, p_idx = new_b
            if o_txt != n_txt:
                left_inner, right_inner = render_inline_word_diff(o_txt, n_txt)
            else:
                left_inner = html.escape(o_txt)
                right_inner = html.escape(n_txt)
            badge = '<span class="cmp-badge">Заголовок главы</span> ' if (o_kind != n_kind and n_kind == "h") else ""
            left_cls = f"cmp-cell cmp-left {_cell_cls(o_kind)}"
            right_cls = f"cmp-cell cmp-right {_cell_cls(n_kind)}"
            search_src = n_txt[:55]
        elif old_b is not None:
            o_kind, o_txt, _ = old_b
            p_idx = None
            left_inner = f'<mark class="w-del">{html.escape(o_txt)}</mark>'
            right_inner = '<span class="cmp-empty">— удалено / склеено —</span>'
            badge = ""
            left_cls = f"cmp-cell cmp-left {_cell_cls(o_kind)}"
            right_cls = "cmp-cell cmp-right cmp-empty-cell"
            search_src = o_txt[:55]
        else:
            assert new_b is not None
            n_kind, n_txt, p_idx = new_b
            left_inner = '<span class="cmp-empty">— добавлено —</span>'
            right_inner = f'<mark class="w-ins">{html.escape(n_txt)}</mark>'
            badge = '<span class="cmp-badge">Заголовок главы</span> ' if n_kind == "h" else ""
            left_cls = "cmp-cell cmp-left cmp-empty-cell"
            right_cls = f"cmp-cell cmp-right {_cell_cls(n_kind)}"
            search_src = n_txt[:55]

        ds = html.escape(search_src, quote=True)
        p_attr = f' data-p-idx="{p_idx}"' if p_idx is not None else ""
        if p_idx is not None:
            right_cls += " cmp-editable"

        if is_chg:
            row_cls = "cmp-row is-changed"
            chg_attr = f' data-change-idx="{chg_seq}"'
            chg_seq += 1
        elif is_ctx:
            row_cls = "cmp-row is-unchanged is-context"
            chg_attr = ""
        else:
            row_cls = "cmp-row is-unchanged"
            chg_attr = ""

        out.append(
            f'<div class="{row_cls}"{chg_attr}>'
            f'<div class="{left_cls}">{left_inner}</div>'
            f'<div class="{right_cls}"{p_attr} data-search="{ds}">{badge}{right_inner}</div>'
            f'</div>'
        )

    _flush_gap(always_show=is_light)
    return {
        "html": "".join(out),
        "changed_count": changed_count,
        "total_rows": n_rows,
        "is_light": is_light,
    }
