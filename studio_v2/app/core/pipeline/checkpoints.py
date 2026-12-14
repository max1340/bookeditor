# -*- coding: utf-8 -*-
"""Чекпоинты корректуры (Resume): подпись источника, пресета, TTL."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path

from ..config import get_checkpoints_dir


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
