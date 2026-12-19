# -*- coding: utf-8 -*-
"""Чекпоинты корректуры (Resume): подпись источника, пресета, TTL.

Формат v5 расширяет прежний пейлоад для честного продолжения обработки:
* ``completed_stages`` — список завершённых этапов пайплайна;
* ``snapshot_path`` / ``snapshot_stage`` / ``snapshot_sha256`` — ссылка на
  XML-снапшот документа внутри каталога чекпоинта;
* ``offline_edits`` — накопленные правки офлайн-этапов (EditItem-совместимые
  словари);
* ``auto_dictionary`` (и синхронный legacy-ключ ``book_proper_nouns``) —
  автословарь книги;
* ``usage`` / ``ai_usage`` / ``cost_usd`` — накопленные токены и стоимость;
* ``source_sha256`` — SHA-256 исходного файла;
* ``preprocess_fingerprint`` (и алиас ``settings_fingerprint``) — отпечаток
  настроек препроцессинга, который формирует вызывающий код (engine);
* ``completed_batches`` / ``processed_batches`` / ``chunk_index`` — прогресс
  по порциям.

Старые чекпоинты v3/v4 (и неизвестные будущие версии) не считаются валидным
Resume: они безопасно игнорируются и могут быть удалены по SHA источника.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import time
from pathlib import Path
from typing import Any, Callable

from .. import diagnostics
from ..config import get_checkpoints_dir

_log = logging.getLogger(diagnostics.LOGGER_NAME)


CHECKPOINT_VERSION = 5
DEFAULT_CHECKPOINT_TTL_DAYS = 7
DEFAULT_SNAPSHOT_STAGE = "preprocess"

# Порядок этапов пайплайна и их веса для расчёта общего прогресса.
# Значения синхронизированы с _run_pipeline в engine.py:
# * с активной Вычиткой (proofread): 2 + 4 + 6 + 4 + 2 + 80 + 2 = 100;
# * без Вычитки: 5 + 25 + 30 + 20 + 10 + 10 = 100.
STAGE_ORDER: tuple[str, ...] = (
    "encoding",
    "structure",
    "ocr",
    "headings",
    "metadata",
    "proofread",
    "save",
)

STAGE_WEIGHTS_WITH_PROOFREAD: dict[str, float] = {
    "encoding": 2.0,
    "structure": 4.0,
    "ocr": 6.0,
    "headings": 4.0,
    "metadata": 2.0,
    "proofread": 80.0,
    "save": 2.0,
}

STAGE_WEIGHTS_WITHOUT_PROOFREAD: dict[str, float] = {
    "encoding": 5.0,
    "structure": 25.0,
    "ocr": 30.0,
    "headings": 20.0,
    "metadata": 10.0,
    "save": 10.0,
}

_CHECKPOINT_SHA_CACHE: dict[tuple[str, int, int], str] = {}
_CHECKPOINT_SHA_CACHE_MAX = 2048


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
    if len(_CHECKPOINT_SHA_CACHE) >= _CHECKPOINT_SHA_CACHE_MAX:
        try:
            _CHECKPOINT_SHA_CACHE.pop(next(iter(_CHECKPOINT_SHA_CACHE)))
        except StopIteration:
            pass
    _CHECKPOINT_SHA_CACHE[cache_key] = value
    return value


def make_checkpoint_sig(path: Path) -> str:
    """Возвращает SHA-256 содержимого исходного файла для чекпоинта."""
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
    char_budget: int | None = None,
    max_paragraphs: int | None = None,
    algorithm_version: int = CHECKPOINT_VERSION,
) -> str:
    """Канонический отпечаток пресета, влияющего на разбиение и восстановление порций.

    Начиная с v5 в отпечаток входят эффективный символьный бюджет, предел
    абзацев и версия алгоритма. Параметр ``concurrency`` сохранён для
    обратной совместимости вызовов, но намеренно не влияет на отпечаток.
    """
    # Намеренно не включаем параллельность (concurrency) в отпечаток v5.
    _ = concurrency
    preset = {
        "mode": "full" if str(mode or "smart").lower() == "full" else "smart",
        "batch_size": max(10, min(60, int(batch_size or 25))),
        "custom_dictionary": sorted({str(x or "").strip() for x in (custom_dictionary or []) if str(x or "").strip()}),
        "verify_review_edits": bool(verify_review_edits),
        "ai_arbiter_enabled": bool(ai_arbiter_enabled),
        "arbiter_threshold": int(arbiter_threshold or 0),
        "char_budget": max(0, int(char_budget or 0)),
        "max_paragraphs": max(0, int(max_paragraphs or 0)),
        "algorithm_version": int(algorithm_version or CHECKPOINT_VERSION),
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


# ---------------------------------------------------------------------------
# Внутренние помощники нормализации и атомарной записи
# ---------------------------------------------------------------------------


def _normalize_string_list(value: Any) -> list[str]:
    """Приводит значение к списку уникальных непустых строк (порядок сохраняется)."""
    if isinstance(value, str):
        items: list[Any] = [value]
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = str(item or "").strip()
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _normalize_stage_set(stages: Any) -> set[str] | None:
    """Приводит перечень этапов к множеству строк; None означает «не задано»."""
    if stages is None:
        return None
    if isinstance(stages, str):
        raw: list[Any] = [stages]
    else:
        try:
            raw = list(stages)
        except TypeError:
            return None
    out: set[str] = set()
    for item in raw:
        text = str(item or "").strip()
        if text:
            out.add(text)
    return out


def _clamp_fraction(value: Any) -> float:
    """Безопасно приводит локальную долю этапа к диапазону 0..1."""
    if isinstance(value, bool):
        return 0.0
    try:
        fraction = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(fraction):
        return 0.0
    return max(0.0, min(1.0, fraction))


def _coerce_pct(value: Any) -> float | None:
    """Возвращает валидный процент 0..100 или None для некорректного значения."""
    if isinstance(value, bool):
        return None
    try:
        pct = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(pct) or pct < 0.0 or pct > 100.0:
        return None
    return pct


def _safe_nonneg_int(value: Any) -> int:
    """Безопасно приводит значение к неотрицательному целому."""
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def stage_weights_for(enabled_stages: Any = None) -> dict[str, float]:
    """Возвращает карту весов этапов для набора enabled-этапов.

    Если ``enabled_stages`` не задан или содержит ``proofread``, используется
    карта с весом Вычитки 80%. Если Вычитка отключена — карта без неё.
    """
    enabled = _normalize_stage_set(enabled_stages)
    if enabled is None or "proofread" in enabled:
        return dict(STAGE_WEIGHTS_WITH_PROOFREAD)
    return dict(STAGE_WEIGHTS_WITHOUT_PROOFREAD)


def compute_overall_progress(
    completed_stages,
    *,
    enabled_stages=None,
    current_stage=None,
    stage_fraction=0.0,
    proofread_done=0,
    proofread_total=0,
) -> float:
    """Вычисляет общий прогресс обработки книги в процентах (0..100, float).

    Сигнатура:
        ``compute_overall_progress(completed_stages, *, enabled_stages=None,
        current_stage=None, stage_fraction=0.0, proofread_done=0,
        proofread_total=0) -> float``

    Правила:
    * веса этапов синхронизированы с ``engine._run_pipeline`` (с Вычиткой и без);
    * disabled/skipped этап считается закрытым: его вес засчитывается, а веса
      учитываемых этапов нормализуются к 100% (сумма карты равна 100);
    * завершённые этапы из ``completed_stages`` дают полный вес;
    * для активного ``current_stage`` добавляется ``вес * локальная доля``:
      для ``proofread`` это ``proofread_done / proofread_total`` (при
      ``proofread_total > 0``), для остальных этапов — ``stage_fraction``;
    * завершённый этап ``save`` всегда даёт 100.0; незавершённый run
      ограничен 99.0%.
    """
    completed = _normalize_stage_set(completed_stages) or set()
    enabled = _normalize_stage_set(enabled_stages)
    weights = stage_weights_for(enabled)
    if enabled is None:
        enabled = set(STAGE_ORDER)

    total_weight = sum(weights.values())
    if total_weight <= 0.0:
        return 100.0 if "save" in completed else 0.0

    eff_current = str(current_stage or "").strip()

    def _local_fraction(stage: str) -> float:
        if stage == "proofread":
            total_b = _safe_nonneg_int(proofread_total)
            done_b = _safe_nonneg_int(proofread_done)
            if total_b > 0:
                return max(0.0, min(1.0, done_b / total_b))
            return _clamp_fraction(stage_fraction)
        return _clamp_fraction(stage_fraction)

    accumulated = 0.0
    for stage, weight in weights.items():
        if stage not in enabled:
            # Отключённый/пропущенный этап считается закрытым.
            accumulated += weight
        elif stage in completed:
            accumulated += weight
        elif stage == eff_current:
            accumulated += weight * _local_fraction(stage)

    if "save" in completed:
        return 100.0
    pct = (accumulated / total_weight) * 100.0
    return max(0.0, min(99.0, pct))


def _normalize_fingerprint(value: Any) -> str:
    """Нормализует отпечаток настроек препроцессинга к строке."""
    return str(value or "").strip()


def _edit_to_dict(item: Any) -> dict | None:
    """Сериализует dict или EditItem-совместимый объект в словарь."""
    if isinstance(item, dict):
        return dict(item)
    to_dict = getattr(item, "to_dict", None)
    if callable(to_dict):
        try:
            data = to_dict()
            if isinstance(data, dict):
                return dict(data)
        except Exception:
            return None
    fields = getattr(item, "__dataclass_fields__", None)
    if isinstance(fields, dict):
        try:
            return {name: getattr(item, name) for name in fields}
        except Exception:
            return None
    return None


def _normalize_edit_list(value: Any) -> list[dict]:
    """Приводит список правок к списку сериализуемых словарей."""
    if value is None:
        return []
    if isinstance(value, dict):
        items: list[Any] = [value]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        return []
    out: list[dict] = []
    for item in items:
        data = _edit_to_dict(item)
        if data is not None:
            out.append(data)
    return out


def _accumulate_usage(base: Any, delta: Any) -> dict:
    """Суммирует числовые поля статистики токенов/стоимости, сохраняя прочие ключи."""
    out = dict(base) if isinstance(base, dict) else {}
    if not isinstance(delta, dict):
        return out
    for key, value in delta.items():
        if isinstance(value, bool):
            out[key] = value
        elif isinstance(value, (int, float)):
            prev = out.get(key, 0)
            if isinstance(prev, bool) or not isinstance(prev, (int, float)):
                prev = 0
            out[key] = prev + value
        elif isinstance(value, dict):
            out[key] = _accumulate_usage(out.get(key), value)
        else:
            out[key] = value
    return out


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    """Атомарно пишет байты в файл через временный файл и ``os.replace``."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            try:
                fh.flush()
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp, target)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def _atomic_write_text(target: Path, text: str) -> None:
    """Атомарно пишет UTF-8 текст в файл."""
    _atomic_write_bytes(target, str(text).encode("utf-8"))


def _write_checkpoint_payload(checkpoint_path: Path, data: dict) -> None:
    """Атомарно сохраняет JSON-пейлоад чекпоинта."""
    _atomic_write_text(Path(checkpoint_path), json.dumps(data, ensure_ascii=False))


def _prepare_checkpoint_payload(
    path: Path,
    payload: dict | None,
    *,
    preset_sig: str | None = None,
) -> dict:
    """Нормализует пейлоад к формату v5, заполняя безопасные значения по умолчанию."""
    data = dict(payload or {})
    try:
        current_version = int(data.get("version") or 0)
    except (TypeError, ValueError):
        current_version = 0
    data["version"] = max(current_version, CHECKPOINT_VERSION)

    if not data.get("source_sha256"):
        try:
            data["source_sha256"] = _file_sha256(Path(path))
        except OSError:
            pass
    if not data.get("source_sig"):
        data["source_sig"] = data.get("source_sha256") or make_checkpoint_sig(path)

    eff_preset = str(preset_sig or data.get("preset_sig") or "")
    if eff_preset:
        data["preset_sig"] = eff_preset

    # Завершённые этапы пайплайна.
    data["completed_stages"] = _normalize_string_list(data.get("completed_stages"))

    # Правки офлайн-этапов (EditItem-совместимые словари).
    raw_edits = data.get("offline_edits")
    if raw_edits is None and "edits" in data:
        raw_edits = data.get("edits")
    data["offline_edits"] = _normalize_edit_list(raw_edits)

    # Автословарь книги: новый ключ auto_dictionary + совместимость с book_proper_nouns.
    auto_names = _normalize_string_list(data.get("auto_dictionary"))
    legacy_names = _normalize_string_list(data.get("book_proper_nouns"))
    merged_names = auto_names + [name for name in legacy_names if name not in auto_names]
    has_any_names_field = "auto_dictionary" in data or "book_proper_nouns" in data
    if merged_names or has_any_names_field:
        data["auto_dictionary"] = merged_names
        data["book_proper_nouns"] = merged_names

    # Статистика токенов/стоимости.
    raw_usage = data.get("usage")
    if not isinstance(raw_usage, dict):
        raw_usage = data.get("ai_usage") if isinstance(data.get("ai_usage"), dict) else {}
    usage = dict(raw_usage)
    data["usage"] = usage
    if not isinstance(data.get("ai_usage"), dict):
        data["ai_usage"] = dict(usage)
    if usage.get("cost_usd") is not None:
        data["cost_usd"] = usage.get("cost_usd")

    # Отпечаток настроек препроцессинга (два взаимозаменяемых имени поля).
    fingerprint = _normalize_fingerprint(
        data.get("preprocess_fingerprint") or data.get("settings_fingerprint")
    )
    if fingerprint:
        data["preprocess_fingerprint"] = fingerprint
        data["settings_fingerprint"] = fingerprint

    # Прогресс по порциям: completed_batches/processed_batches + chunk_index.
    completed_raw = data.get("completed_batches")
    if completed_raw is None:
        completed_raw = data.get("processed_batches")
    try:
        completed_int = max(0, int(completed_raw or 0))
    except (TypeError, ValueError):
        completed_int = 0
    if (
        "completed_batches" in data
        or "processed_batches" in data
        or data["version"] >= CHECKPOINT_VERSION
    ):
        data["completed_batches"] = completed_int
        data["processed_batches"] = completed_int
    if "chunk_index" in data:
        try:
            data["chunk_index"] = max(0, int(data.get("chunk_index") or 0))
        except (TypeError, ValueError):
            data["chunk_index"] = 0
    elif data["version"] >= CHECKPOINT_VERSION:
        data["chunk_index"] = 0

    if data.get("snapshot_path") is not None:
        data["snapshot_path"] = str(data.get("snapshot_path") or "")
    if data.get("snapshot_stage") is not None:
        data["snapshot_stage"] = str(data.get("snapshot_stage") or "")

    # Необязательные поля общего прогресса (обратносовместимо с v5).
    # ``pct`` остаётся алиасом ``overall_pct``.
    overall_pct = _coerce_pct(data.get("overall_pct"))
    if overall_pct is None:
        overall_pct = _coerce_pct(data.get("pct"))
    if overall_pct is not None:
        data["overall_pct"] = overall_pct
        data["pct"] = overall_pct
    if "enabled_stages" in data:
        data["enabled_stages"] = _normalize_string_list(data.get("enabled_stages"))
    if "current_stage" in data:
        data["current_stage"] = str(data.get("current_stage") or "").strip()
    if "stage_fraction" in data:
        data["stage_fraction"] = _clamp_fraction(data.get("stage_fraction"))
    return data


def _remove_checkpoint_sidecars(checkpoint_path: Path) -> None:
    """Удаляет снапшоты, принадлежащие указанному JSON-чекпоинту."""
    cp = Path(checkpoint_path)
    try:
        for side in cp.parent.glob(f"{cp.stem}.snapshot.*"):
            try:
                if side.is_file():
                    side.unlink()
            except OSError:
                pass
    except OSError:
        pass


def _safe_stage_name(stage_name: str) -> str:
    """Делает безопасное имя этапа для файла снапшота."""
    raw = str(stage_name or "").strip()
    cleaned = "".join(ch if (ch.isalnum() or ch in "-_") else "_" for ch in raw)
    return cleaned[:48] or DEFAULT_SNAPSHOT_STAGE


def _attach_snapshot_metadata_if_missing(checkpoint_path: Path, data: dict) -> None:
    """Подхватывает метаданные последнего снапшота, если их нет в пейлоаде."""
    if data.get("snapshot_path"):
        return
    cp = Path(checkpoint_path)
    if cp.is_file():
        try:
            existing = json.loads(cp.read_text(encoding="utf-8"))
        except Exception:
            existing = None
        if isinstance(existing, dict):
            try:
                existing_version = int(existing.get("version") or 0)
            except (TypeError, ValueError):
                existing_version = 0
            if existing_version != CHECKPOINT_VERSION:
                # Несовместимый старый чекпоинт: не наследуем его снапшоты,
                # а безопасно подчищаем sidecar-файлы.
                _remove_checkpoint_sidecars(cp)
                existing = None
        if isinstance(existing, dict) and existing.get("snapshot_path"):
            old_sha = str(existing.get("source_sha256") or "").strip().lower()
            new_sha = str(data.get("source_sha256") or "").strip().lower()
            if not old_sha or not new_sha or old_sha == new_sha:
                for key in (
                    "snapshot_path",
                    "snapshot_stage",
                    "snapshot_sha256",
                    "snapshot_updated_at",
                ):
                    if existing.get(key) is not None and data.get(key) is None:
                        data[key] = existing.get(key)
    if data.get("snapshot_path"):
        return
    try:
        candidates = [p for p in cp.parent.glob(f"{cp.stem}.snapshot.*.xml") if p.is_file()]
        if candidates:
            newest = max(candidates, key=lambda p: p.stat().st_mtime)
            prefix = cp.stem + ".snapshot."
            stage = ""
            if newest.name.startswith(prefix) and newest.name.endswith(".xml"):
                stage = newest.name[len(prefix):-4]
            data["snapshot_path"] = newest.name
            data["snapshot_stage"] = stage
            data["snapshot_updated_at"] = newest.stat().st_mtime
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Валидация и чтение
# ---------------------------------------------------------------------------


def _fingerprint_matches(
    data: dict,
    expected_fingerprint: str | None,
    *,
    require_fingerprint: bool = False,
) -> bool:
    """Проверяет совместимость отпечатка настроек препроцессинга.

    Старые v3-чекпоинты без отпечатка считаются совместимыми, если
    ``require_fingerprint`` не задан явно.
    """
    expected = _normalize_fingerprint(expected_fingerprint)
    payload_fp = _normalize_fingerprint(
        data.get("preprocess_fingerprint") or data.get("settings_fingerprint")
    )
    if expected:
        if payload_fp:
            return payload_fp == expected
        return not require_fingerprint
    if require_fingerprint:
        return bool(payload_fp)
    return True


def _normalize_checkpoint_pipeline_mode(value: str | None) -> str:
    return "native_epub" if str(value or "").strip().lower() == "native_epub" else "fb2"


def _checkpoint_payload_matches(
    data: dict,
    path: Path,
    *,
    mode: str | None = None,
    preset_sig: str | None = None,
    preprocess_fingerprint: str | None = None,
    settings_fingerprint: str | None = None,
    require_fingerprint: bool = False,
    required_version: int | None = None,
    source_sha256: str | None = None,
    pipeline_mode: str | None = None,
) -> bool:
    if not isinstance(data, dict):
        return False
    if required_version is not None:
        try:
            payload_version = int(data.get("version") or 0)
        except (TypeError, ValueError):
            payload_version = 0
        if payload_version != int(required_version):
            return False
    if pipeline_mode is not None:
        if _normalize_checkpoint_pipeline_mode(data.get("pipeline_mode")) != _normalize_checkpoint_pipeline_mode(pipeline_mode):
            return False
    if mode is not None and str(data.get("proofread_mode") or "") != mode:
        return False
    # Legacy-чекпоинты пресета не имеют и допускаются при совпадении режима.
    if preset_sig and data.get("preset_sig") and str(data.get("preset_sig")) != preset_sig:
        return False
    expected_fp = preprocess_fingerprint or settings_fingerprint
    if not _fingerprint_matches(data, expected_fp, require_fingerprint=require_fingerprint):
        return False
    current_sha = str(source_sha256 or "").strip().lower()
    if not current_sha:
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
    return True


def _iter_checkpoint_payloads(checkpoint_dir: Path | None = None):
    base_dir = Path(checkpoint_dir) if checkpoint_dir is not None else get_checkpoints_dir()
    if not base_dir.is_dir():
        return
    files = sorted(base_dir.glob("proofread_*.json"), key=lambda p: p.stat().st_mtime if p.exists() else 0)
    for cp in files:
        try:
            data = json.loads(cp.read_text(encoding="utf-8"))
        except Exception as exc:
            _log.warning("Повреждённый JSON чекпоинта %s пропущен: %s", cp, exc)
            continue
        if isinstance(data, dict):
            yield cp, data


def _newest_checkpoint(
    path: Path,
    checkpoint_dir: Path | None = None,
    *,
    mode: str | None = None,
    preset_sig: str | None = None,
    preprocess_fingerprint: str | None = None,
    settings_fingerprint: str | None = None,
    require_fingerprint: bool = False,
    required_version: int | None = CHECKPOINT_VERSION,
    source_sha256: str | None = None,
    pipeline_mode: str | None = None,
) -> tuple[Path, dict] | None:
    found = None
    for cp, data in _iter_checkpoint_payloads(checkpoint_dir):
        if _checkpoint_payload_matches(
            data,
            path,
            mode=mode,
            preset_sig=preset_sig,
            preprocess_fingerprint=preprocess_fingerprint,
            settings_fingerprint=settings_fingerprint,
            require_fingerprint=require_fingerprint,
            required_version=required_version,
            source_sha256=source_sha256,
            pipeline_mode=pipeline_mode,
        ):
            found = (cp, data)
    return found


def _is_checkpoint_expired(data: dict, max_age_days: float | None) -> bool:
    if max_age_days is None:
        return False
    updated_at = float(data.get("updated_at") or 0.0)
    if updated_at and time.time() - updated_at > float(max_age_days) * 24 * 3600:
        return True
    return False


def validate_checkpoint_resume(
    path: Path,
    payload: dict | None,
    *,
    mode: str | None = None,
    preset_sig: str | None = None,
    preprocess_fingerprint: str | None = None,
    settings_fingerprint: str | None = None,
    require_fingerprint: bool = False,
    max_age_days: float | None = DEFAULT_CHECKPOINT_TTL_DAYS,
    required_version: int | None = CHECKPOINT_VERSION,
    pipeline_mode: str | None = None,
) -> bool:
    """Проверяет, что чекпоинт валиден для продолжения обработки файла.

    Учитывает версию схемы (по умолчанию только актуальная v5), SHA-256
    исходника, режим, пресет, отпечаток настроек препроцессинга и срок
    жизни. Старые версии отклоняются как несовместимый Resume.
    """
    try:
        if not isinstance(payload, dict):
            return False
        if not _checkpoint_payload_matches(
            payload,
            Path(path),
            mode=mode,
            preset_sig=preset_sig,
            preprocess_fingerprint=preprocess_fingerprint,
            settings_fingerprint=settings_fingerprint,
            require_fingerprint=require_fingerprint,
            required_version=required_version,
            pipeline_mode=pipeline_mode,
        ):
            return False
        if _is_checkpoint_expired(payload, max_age_days):
            return False
        return True
    except Exception:
        return False


def load_resume_checkpoint(
    path: Path,
    checkpoint_dir: Path | None = None,
    *,
    mode: str | None = None,
    preset_sig: str | None = None,
    preprocess_fingerprint: str | None = None,
    settings_fingerprint: str | None = None,
    require_fingerprint: bool = False,
    max_age_days: float | None = DEFAULT_CHECKPOINT_TTL_DAYS,
    pipeline_mode: str | None = None,
) -> dict | None:
    """Загружает самый свежий валидный чекпоинт, пригодный для Resume."""
    try:
        source = Path(path)
        found = _newest_checkpoint(
            source,
            checkpoint_dir=checkpoint_dir,
            mode=mode,
            preset_sig=preset_sig,
            preprocess_fingerprint=preprocess_fingerprint,
            settings_fingerprint=settings_fingerprint,
            require_fingerprint=require_fingerprint,
            required_version=CHECKPOINT_VERSION,
            pipeline_mode=pipeline_mode,
        )
        if not found:
            return None
        _cp, data = found
        if not validate_checkpoint_resume(
            source,
            data,
            mode=mode,
            preset_sig=preset_sig,
            preprocess_fingerprint=preprocess_fingerprint,
            settings_fingerprint=settings_fingerprint,
            require_fingerprint=require_fingerprint,
            max_age_days=max_age_days,
            required_version=CHECKPOINT_VERSION,
            pipeline_mode=pipeline_mode,
        ):
            return None
        return data
    except Exception as exc:
        _log.warning("Не удалось загрузить чекпоинт для %s: %s", path, exc)
        return None


def get_proofread_checkpoint_info(
    path: Path,
    checkpoint_dir: Path | None = None,
    *,
    preset_sig: str | None = None,
    preprocess_fingerprint: str | None = None,
    settings_fingerprint: str | None = None,
    source_sha256: str | None = None,
    pipeline_mode: str | None = None,
) -> dict | None:
    """Возвращает метаданные прогресса чекпоинта, включая счётчики порций и этапов.

    Процент общего прогресса берётся из сохранённого ``overall_pct``/``pct``
    (если значение валидно), иначе вычисляется через
    :func:`compute_overall_progress` по ``completed_stages`` и прогрессу порций
    Вычитки. Поля ``enabled_stages``/``current_stage``/``stage_fraction``
    учитываются при наличии и остаются обратносовместимыми для старых v5.
    """
    try:
        found = _newest_checkpoint(
            path,
            checkpoint_dir=checkpoint_dir,
            preset_sig=preset_sig,
            preprocess_fingerprint=preprocess_fingerprint,
            settings_fingerprint=settings_fingerprint,
            required_version=CHECKPOINT_VERSION,
            source_sha256=source_sha256,
            pipeline_mode=pipeline_mode,
        )
        if not found:
            return None
        _cp, data = found
        completed_stages = _normalize_string_list(data.get("completed_stages"))
        done = _safe_nonneg_int(data.get("completed_batches", 0))
        total = _safe_nonneg_int(data.get("total_batches", 0))
        if total > 0:
            done = min(done, total)
        else:
            done = 0
        has_batch_progress = done > 0 and total > 0
        offline_edits = _normalize_edit_list(data.get("offline_edits"))
        auto_dictionary = _normalize_string_list(
            data.get("auto_dictionary") or data.get("book_proper_nouns")
        )
        snapshot_path = str(data.get("snapshot_path") or "")
        has_edits = bool(offline_edits)
        has_auto_dictionary = bool(auto_dictionary)
        has_snapshot = bool(snapshot_path)
        has_progress = has_batch_progress or bool(completed_stages)
        if not has_progress and not has_edits and not has_auto_dictionary and not has_snapshot:
            return None
        updated_at = float(data.get("updated_at") or 0.0)
        if updated_at and time.time() - updated_at > DEFAULT_CHECKPOINT_TTL_DAYS * 24 * 3600:
            return None

        enabled_stages = _normalize_string_list(data.get("enabled_stages"))
        stage_fraction = _clamp_fraction(data.get("stage_fraction"))
        current_stage = str(data.get("current_stage") or "").strip()
        if not current_stage and has_batch_progress:
            current_stage = "proofread"

        stored_overall = _coerce_pct(data.get("overall_pct"))
        if stored_overall is None:
            stored_overall = _coerce_pct(data.get("pct"))
        if stored_overall is not None:
            overall_pct = stored_overall
            pct_source = "stored"
        else:
            overall_pct = compute_overall_progress(
                completed_stages,
                enabled_stages=enabled_stages or None,
                current_stage=current_stage or None,
                stage_fraction=stage_fraction,
                proofread_done=done,
                proofread_total=total,
            )
            pct_source = "computed"

        pct = max(0, min(100, int(round(overall_pct))))
        if has_batch_progress:
            text = f"Найден сохранённый прогресс ({done} из {total} порций)"
            total_out = total
        elif completed_stages:
            text = f"Найден сохранённый прогресс (этапов: {len(completed_stages)})"
            total_out = 0
        elif has_edits:
            text = f"Найден сохранённый прогресс (правок: {len(offline_edits)})"
            total_out = 0
        elif has_auto_dictionary:
            text = f"Найден сохранённый прогресс (автословарь: {len(auto_dictionary)})"
            total_out = 0
        else:
            text = "Найден сохранённый прогресс (снимок документа)"
            total_out = 0

        return {
            "completed_batches": done,
            "total_batches": total_out,
            "pct": pct,
            "overall_pct": float(overall_pct),
            "pct_source": pct_source,
            "updated_at": updated_at,
            "proofread_mode": str(data.get("proofread_mode") or ""),
            "language": str(data.get("language") or ""),
            "language_profile": str(data.get("language_profile") or "ru"),
            "preset_sig": str(data.get("preset_sig") or ""),
            "version": int(data.get("version") or 0),
            "completed_stages": completed_stages,
            "enabled_stages": enabled_stages,
            "current_stage": current_stage,
            "stage_fraction": stage_fraction,
            "preprocess_fingerprint": str(
                data.get("preprocess_fingerprint") or data.get("settings_fingerprint") or ""
            ),
            "snapshot_path": snapshot_path,
            "offline_edits_count": len(offline_edits),
            "auto_dictionary_count": len(auto_dictionary),
            "has_progress": has_progress,
            "has_offline_edits": has_edits,
            "has_auto_dictionary": has_auto_dictionary,
            "has_snapshot": has_snapshot,
            "text": text,
        }
    except Exception as exc:
        _log.warning("Не удалось получить информацию о чекпоинте для %s: %s", path, exc)
        return None


def has_proofread_checkpoint(
    path: Path,
    checkpoint_dir: Path | None = None,
    *,
    pipeline_mode: str | None = None,
    source_sha256: str | None = None,
) -> bool:
    """Проверяет наличие сохранённого чекпоинта корректуры для файла."""
    return get_proofread_checkpoint_info(
        path,
        checkpoint_dir=checkpoint_dir,
        pipeline_mode=pipeline_mode,
        source_sha256=source_sha256,
    ) is not None


def get_proofread_checkpoint_pct(
    path: Path,
    checkpoint_dir: Path | None = None,
    *,
    pipeline_mode: str | None = None,
) -> int | None:
    """Возвращает процент прогресса сохранённого чекпоинта (или None, если его нет)."""
    info = get_proofread_checkpoint_info(path, checkpoint_dir=checkpoint_dir, pipeline_mode=pipeline_mode)
    return int(info["pct"]) if info else None


def load_proofread_checkpoint(
    path: Path,
    mode: str,
    checkpoint_dir: Path | None = None,
    *,
    preset_sig: str | None = None,
    preprocess_fingerprint: str | None = None,
    settings_fingerprint: str | None = None,
    require_fingerprint: bool = False,
    max_age_days: float | None = DEFAULT_CHECKPOINT_TTL_DAYS,
) -> dict | None:
    """Загружает валидный чекпоинт корректуры, если файл, режим и пресет совпадают."""
    return load_resume_checkpoint(
        path,
        checkpoint_dir,
        mode=mode,
        preset_sig=preset_sig,
        preprocess_fingerprint=preprocess_fingerprint,
        settings_fingerprint=settings_fingerprint,
        require_fingerprint=require_fingerprint,
        max_age_days=max_age_days,
    )


# ---------------------------------------------------------------------------
# Сохранение и инкрементальные обновления
# ---------------------------------------------------------------------------


def save_proofread_checkpoint(
    path: Path,
    payload: dict,
    checkpoint_dir: Path | None = None,
    *,
    preset_sig: str | None = None,
) -> None:
    """Атомарно сохраняет прогресс корректуры на диск (формат v5, tmp + replace)."""
    try:
        raw = dict(payload or {})
        raw.setdefault("updated_at", time.time())
        data = _prepare_checkpoint_payload(path, raw, preset_sig=preset_sig)
        eff_preset = str(data.get("preset_sig") or "")
        cp = get_proofread_checkpoint_path(path, checkpoint_dir=checkpoint_dir, preset_sig=eff_preset or None)
        _attach_snapshot_metadata_if_missing(cp, data)
        _write_checkpoint_payload(cp, data)
    except Exception as exc:
        _log.warning("Не удалось сохранить чекпоинт для %s: %s", path, exc)


def update_checkpoint_progress(
    path: Path,
    checkpoint_dir: Path | None = None,
    *,
    preset_sig: str | None = None,
    mode: str | None = None,
    preprocess_fingerprint: str | None = None,
    settings_fingerprint: str | None = None,
    completed_stage: str | None = None,
    completed_stages: list[str] | None = None,
    append_edits: list[Any] | None = None,
    set_edits: list[Any] | None = None,
    auto_dictionary: list[str] | None = None,
    replace_auto_dictionary: bool = False,
    usage_delta: dict | None = None,
    set_usage: dict | None = None,
    completed_batches: int | None = None,
    total_batches: int | None = None,
    batch_index: int | None = None,
    chunk_index: int | None = None,
    overall_pct: float | None = None,
    enabled_stages: list[str] | None = None,
    current_stage: str | None = None,
    stage_fraction: float | None = None,
    extra: dict | None = None,
) -> dict | None:
    """Инкрементально обновляет чекпоинт, не теряя уже сохранённые данные.

    Все изменения применяются к последнему совместимому пейлоаду для этого
    исходника/пресета и атомарно записываются на диск. Если сохранённый
    чекпоинт несовместим по отпечатку настроек препроцессинга, создаётся
    новый пейлоад. Возвращает сохранённый нормализованный словарь или None.
    """
    try:
        source = Path(path)
        eff_fp = _normalize_fingerprint(preprocess_fingerprint or settings_fingerprint)
        found = _newest_checkpoint(source, checkpoint_dir=checkpoint_dir, preset_sig=preset_sig)
        payload: dict
        if found and eff_fp and not _fingerprint_matches(found[1], eff_fp):
            found = None
        if found:
            payload = dict(found[1])
        else:
            payload = {"version": CHECKPOINT_VERSION}

        if mode is not None:
            payload["proofread_mode"] = str(mode)
        if eff_fp:
            payload["preprocess_fingerprint"] = eff_fp
            payload["settings_fingerprint"] = eff_fp

        stages = _normalize_string_list(payload.get("completed_stages"))
        if completed_stages:
            for stage in _normalize_string_list(completed_stages):
                if stage not in stages:
                    stages.append(stage)
        if completed_stage:
            stage = str(completed_stage).strip()
            if stage and stage not in stages:
                stages.append(stage)
        payload["completed_stages"] = stages

        if set_edits is not None:
            payload["offline_edits"] = _normalize_edit_list(set_edits)
        if append_edits:
            current_edits = _normalize_edit_list(payload.get("offline_edits"))
            current_edits.extend(_normalize_edit_list(append_edits))
            payload["offline_edits"] = current_edits

        if auto_dictionary is not None:
            incoming_names = _normalize_string_list(auto_dictionary)
            if replace_auto_dictionary:
                merged_names = incoming_names
            else:
                current_names = _normalize_string_list(
                    payload.get("auto_dictionary") or payload.get("book_proper_nouns")
                )
                merged_names = current_names + [n for n in incoming_names if n not in current_names]
            payload["auto_dictionary"] = merged_names
            payload["book_proper_nouns"] = merged_names

        if set_usage is not None and isinstance(set_usage, dict):
            payload["usage"] = dict(set_usage)
        if usage_delta:
            base_usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
            payload["usage"] = _accumulate_usage(base_usage, usage_delta)
        if isinstance(payload.get("usage"), dict):
            payload["ai_usage"] = dict(payload["usage"])
            if payload["usage"].get("cost_usd") is not None:
                payload["cost_usd"] = payload["usage"].get("cost_usd")

        if total_batches is not None:
            try:
                payload["total_batches"] = max(0, int(total_batches))
            except (TypeError, ValueError):
                pass
        if completed_batches is not None:
            try:
                payload["completed_batches"] = max(0, int(completed_batches))
            except (TypeError, ValueError):
                pass
        if batch_index is not None:
            try:
                batch_int = max(0, int(batch_index))
            except (TypeError, ValueError):
                batch_int = 0
            raw_indexes = payload.get("completed_batch_indexes")
            indexes: list[int] = []
            if isinstance(raw_indexes, list):
                for value in raw_indexes:
                    try:
                        indexes.append(int(value))
                    except (TypeError, ValueError):
                        continue
            if batch_int not in indexes:
                indexes.append(batch_int)
            payload["completed_batch_indexes"] = sorted(indexes)
            if completed_batches is None:
                try:
                    prev_done = int(payload.get("completed_batches") or 0)
                except (TypeError, ValueError):
                    prev_done = 0
                payload["completed_batches"] = max(prev_done, batch_int)
        if chunk_index is not None:
            try:
                payload["chunk_index"] = max(0, int(chunk_index))
            except (TypeError, ValueError):
                pass
        if overall_pct is not None:
            pct_val = _coerce_pct(overall_pct)
            if pct_val is not None:
                payload["overall_pct"] = pct_val
                payload["pct"] = pct_val
        if enabled_stages is not None:
            payload["enabled_stages"] = _normalize_string_list(enabled_stages)
        if current_stage is not None:
            payload["current_stage"] = str(current_stage or "").strip()
        if stage_fraction is not None:
            payload["stage_fraction"] = _clamp_fraction(stage_fraction)
        if extra:
            for key, value in extra.items():
                if value is not None:
                    payload[key] = value

        payload["updated_at"] = time.time()
        data = _prepare_checkpoint_payload(source, payload, preset_sig=preset_sig)
        eff_preset = str(data.get("preset_sig") or "")
        cp = get_proofread_checkpoint_path(source, checkpoint_dir=checkpoint_dir, preset_sig=eff_preset or None)
        _attach_snapshot_metadata_if_missing(cp, data)
        _write_checkpoint_payload(cp, data)
        return data
    except Exception as exc:
        _log.warning("Не удалось обновить чекпоинт для %s: %s", path, exc)
        return None


def mark_checkpoint_stage_completed(
    path: Path,
    stage_name: str,
    checkpoint_dir: Path | None = None,
    *,
    preset_sig: str | None = None,
    mode: str | None = None,
    preprocess_fingerprint: str | None = None,
    settings_fingerprint: str | None = None,
) -> dict | None:
    """Добавляет этап в ``completed_stages``, сохраняя остальные данные."""
    return update_checkpoint_progress(
        path,
        checkpoint_dir,
        preset_sig=preset_sig,
        mode=mode,
        preprocess_fingerprint=preprocess_fingerprint,
        settings_fingerprint=settings_fingerprint,
        completed_stage=stage_name,
    )


def append_checkpoint_edits(
    path: Path,
    edits: list[Any],
    checkpoint_dir: Path | None = None,
    *,
    preset_sig: str | None = None,
    mode: str | None = None,
    preprocess_fingerprint: str | None = None,
    settings_fingerprint: str | None = None,
) -> dict | None:
    """Добавляет сериализуемые правки в ``offline_edits`` без потери прежних."""
    return update_checkpoint_progress(
        path,
        checkpoint_dir,
        preset_sig=preset_sig,
        mode=mode,
        preprocess_fingerprint=preprocess_fingerprint,
        settings_fingerprint=settings_fingerprint,
        append_edits=edits,
    )


def update_checkpoint_auto_dictionary(
    path: Path,
    names: list[str],
    checkpoint_dir: Path | None = None,
    *,
    merge: bool = True,
    preset_sig: str | None = None,
    mode: str | None = None,
    preprocess_fingerprint: str | None = None,
    settings_fingerprint: str | None = None,
) -> dict | None:
    """Обновляет автословарь книги (по умолчанию объединяя имена без дублей)."""
    return update_checkpoint_progress(
        path,
        checkpoint_dir,
        preset_sig=preset_sig,
        mode=mode,
        preprocess_fingerprint=preprocess_fingerprint,
        settings_fingerprint=settings_fingerprint,
        auto_dictionary=names,
        replace_auto_dictionary=not merge,
    )


def accumulate_checkpoint_usage(
    path: Path,
    usage_delta: dict,
    checkpoint_dir: Path | None = None,
    *,
    preset_sig: str | None = None,
    mode: str | None = None,
    preprocess_fingerprint: str | None = None,
    settings_fingerprint: str | None = None,
) -> dict | None:
    """Накопленно прибавляет токены/стоимость к ``usage`` чекпоинта."""
    return update_checkpoint_progress(
        path,
        checkpoint_dir,
        preset_sig=preset_sig,
        mode=mode,
        preprocess_fingerprint=preprocess_fingerprint,
        settings_fingerprint=settings_fingerprint,
        usage_delta=usage_delta,
    )


def update_checkpoint_batches(
    path: Path,
    *,
    completed_batches: int | None = None,
    total_batches: int | None = None,
    batch_index: int | None = None,
    chunk_index: int | None = None,
    checkpoint_dir: Path | None = None,
    preset_sig: str | None = None,
    mode: str | None = None,
    preprocess_fingerprint: str | None = None,
    settings_fingerprint: str | None = None,
) -> dict | None:
    """Обновляет прогресс по порциям/чанкам чекпоинта."""
    return update_checkpoint_progress(
        path,
        checkpoint_dir,
        preset_sig=preset_sig,
        mode=mode,
        preprocess_fingerprint=preprocess_fingerprint,
        settings_fingerprint=settings_fingerprint,
        completed_batches=completed_batches,
        total_batches=total_batches,
        batch_index=batch_index,
        chunk_index=chunk_index,
    )


# ---------------------------------------------------------------------------
# Снапшоты документа (промежуточное состояние после препроцессинга)
# ---------------------------------------------------------------------------


def get_checkpoint_snapshot_path(
    path: Path,
    stage_name: str = DEFAULT_SNAPSHOT_STAGE,
    checkpoint_dir: Path | None = None,
    *,
    preset_sig: str | None = None,
) -> Path:
    """Возвращает путь XML-снапшота внутри каталога чекпоинта."""
    cp = get_proofread_checkpoint_path(path, checkpoint_dir=checkpoint_dir, preset_sig=preset_sig)
    return cp.with_name(f"{cp.stem}.snapshot.{_safe_stage_name(stage_name)}.xml")


def save_checkpoint_snapshot(
    path: Path,
    stage_name: str,
    data: str | bytes | bytearray,
    checkpoint_dir: Path | None = None,
    *,
    preset_sig: str | None = None,
    update_metadata: bool = True,
) -> Path | None:
    """Атомарно сохраняет снапшот книги и (при наличии чекпоинта) его метаданные.

    Принимает XML-текст или байты. Возвращает путь к снапшоту или None при ошибке.
    """
    try:
        if isinstance(data, str):
            raw = data.encode("utf-8")
        elif isinstance(data, (bytes, bytearray)):
            raw = bytes(data)
        else:
            raw = str(data).encode("utf-8")
        cp = get_proofread_checkpoint_path(path, checkpoint_dir=checkpoint_dir, preset_sig=preset_sig)
        snap = get_checkpoint_snapshot_path(
            path, stage_name, checkpoint_dir=checkpoint_dir, preset_sig=preset_sig
        )
        _atomic_write_bytes(snap, raw)
        if update_metadata and cp.is_file():
            try:
                payload = json.loads(cp.read_text(encoding="utf-8"))
            except Exception as exc:
                _log.warning("Повреждённый JSON чекпоинта %s при сохранении снапшота: %s", cp, exc)
                payload = None
            if isinstance(payload, dict):
                payload["snapshot_path"] = snap.name
                payload["snapshot_stage"] = str(stage_name or "")
                payload["snapshot_sha256"] = hashlib.sha256(raw).hexdigest()
                payload["snapshot_updated_at"] = time.time()
                payload["updated_at"] = time.time()
                eff_preset = str(preset_sig or payload.get("preset_sig") or "")
                if eff_preset:
                    payload["preset_sig"] = eff_preset
                if not payload.get("completed_stages"):
                    payload.setdefault("completed_stages", [])
                _write_checkpoint_payload(cp, payload)
        return snap
    except Exception as exc:
        _log.warning("Не удалось сохранить снапшот чекпоинта для %s: %s", path, exc)
        return None


def load_checkpoint_snapshot(
    path: Path,
    stage_name: str | None = None,
    checkpoint_dir: Path | None = None,
    *,
    preset_sig: str | None = None,
    as_text: bool = True,
) -> str | bytes | None:
    """Читает снапшот документа.

    Если ``stage_name`` не задан, используется путь из пейлоада чекпоинта,
    а при его отсутствии — самый свежий снапшот этого чекпоинта.
    """
    try:
        cp = get_proofread_checkpoint_path(path, checkpoint_dir=checkpoint_dir, preset_sig=preset_sig)
        snap: Path | None = None
        if stage_name is None:
            if cp.is_file():
                try:
                    payload = json.loads(cp.read_text(encoding="utf-8"))
                except Exception as exc:
                    _log.warning("Повреждённый JSON чекпоинта %s при чтении снапшота: %s", cp, exc)
                    payload = None
                if isinstance(payload, dict) and payload.get("snapshot_path"):
                    candidate = cp.parent / Path(str(payload["snapshot_path"])).name
                    if candidate.is_file():
                        snap = candidate
            if snap is None:
                try:
                    candidates = [
                        p for p in cp.parent.glob(f"{cp.stem}.snapshot.*.xml") if p.is_file()
                    ]
                except OSError:
                    candidates = []
                if candidates:
                    snap = max(candidates, key=lambda p: p.stat().st_mtime)
        else:
            snap = cp.with_name(f"{cp.stem}.snapshot.{_safe_stage_name(stage_name)}.xml")
        if snap is None or not snap.is_file():
            return None
        raw = snap.read_bytes()
        if as_text:
            try:
                return raw.decode("utf-8")
            except UnicodeDecodeError:
                return raw.decode("utf-8", errors="replace")
        return raw
    except Exception as exc:
        _log.warning("Не удалось прочитать снапшот чекпоинта для %s: %s", path, exc)
        return None


# ---------------------------------------------------------------------------
# Очистка
# ---------------------------------------------------------------------------


def clear_proofread_checkpoint(
    path: Path,
    checkpoint_dir: Path | None = None,
    *,
    preset_sig: str | None = None,
    pipeline_mode: str | None = None,
    source_sha256: str | None = None,
) -> None:
    """Удаляет чекпоинты файла и их снапшоты.

    Без пресета очищает все пресеты этого исходника (в пределах ``pipeline_mode``, если задан).
    """
    try:
        targets: set[Path] = set()
        if pipeline_mode is None:
            targets.add(get_proofread_checkpoint_path(path, checkpoint_dir=checkpoint_dir))
            if preset_sig:
                targets.add(get_proofread_checkpoint_path(path, checkpoint_dir=checkpoint_dir, preset_sig=preset_sig))
        for cp, data in list(_iter_checkpoint_payloads(checkpoint_dir)):
            # Без required_version: очистка должна находить и старые v3/v4
            # чекпоинты этого исходника по SHA и безопасно их удалять.
            if _checkpoint_payload_matches(
                data,
                path,
                preset_sig=preset_sig,
                pipeline_mode=pipeline_mode,
                source_sha256=source_sha256,
            ):
                targets.add(cp)
        for cp in targets:
            try:
                if cp.is_file():
                    cp.unlink()
                tmp = cp.with_name(cp.name + ".tmp")
                if tmp.is_file():
                    tmp.unlink()
            except OSError as exc:
                _log.warning("Не удалось удалить файл чекпоинта %s: %s", cp, exc)
            _remove_checkpoint_sidecars(cp)
    except Exception as exc:
        _log.warning("Не удалось очистить чекпоинт для %s: %s", path, exc)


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
            except Exception as exc:
                _log.warning("Повреждённый JSON чекпоинта %s при очистке: %s", cp, exc)
            if stamp < cutoff:
                cp.unlink()
                removed += 1
                if cp.name.endswith(".json"):
                    _remove_checkpoint_sidecars(cp)
        except OSError:
            continue
    # Подчищаем осиротевшие снапшоты, у которых уже нет JSON-чекпоинта.
    try:
        for snap in list(base_dir.glob("proofread_*.snapshot.*")):
            try:
                owner_name = snap.name.split(".snapshot.", 1)[0] + ".json"
                if (base_dir / owner_name).is_file():
                    continue
                if snap.stat().st_mtime < cutoff:
                    snap.unlink()
                    removed += 1
            except OSError:
                continue
    except OSError:
        pass
    return removed


# ---------------------------------------------------------------------------
# Удобный объектный фасад для engine / следующих подзадач
# ---------------------------------------------------------------------------


class CheckpointStore:
    """Файловый менеджер чекпоинта одного исходного файла (Resume v5).

    Инкапсулирует путь чекпоинта, снапшоты и инкрементальные обновления.
    Атомарность обеспечивается записью во временный файл и ``os.replace``.
    """

    def __init__(
        self,
        source_path: Path,
        checkpoint_dir: Path | None = None,
        *,
        preset_sig: str | None = None,
    ) -> None:
        self.source_path = Path(source_path)
        self.checkpoint_dir = Path(checkpoint_dir) if checkpoint_dir is not None else None
        self.preset_sig = str(preset_sig or "") or None

    @property
    def path(self) -> Path:
        """Путь JSON-файла чекпоинта."""
        return get_proofread_checkpoint_path(
            self.source_path,
            checkpoint_dir=self.checkpoint_dir,
            preset_sig=self.preset_sig,
        )

    def load(
        self,
        mode: str | None = None,
        *,
        preprocess_fingerprint: str | None = None,
        settings_fingerprint: str | None = None,
        require_fingerprint: bool = False,
        max_age_days: float | None = DEFAULT_CHECKPOINT_TTL_DAYS,
    ) -> dict | None:
        """Загружает валидный для Resume чекпоинт (или None)."""
        return load_resume_checkpoint(
            self.source_path,
            self.checkpoint_dir,
            mode=mode,
            preset_sig=self.preset_sig,
            preprocess_fingerprint=preprocess_fingerprint,
            settings_fingerprint=settings_fingerprint,
            require_fingerprint=require_fingerprint,
            max_age_days=max_age_days,
        )

    def save(self, payload: dict) -> None:
        """Атомарно сохраняет пейлоад чекпоинта."""
        save_proofread_checkpoint(
            self.source_path,
            payload,
            checkpoint_dir=self.checkpoint_dir,
            preset_sig=self.preset_sig,
        )

    def update(self, **kwargs: Any) -> dict | None:
        """Инкрементально обновляет чекпоинт (см. ``update_checkpoint_progress``)."""
        kwargs.setdefault("preset_sig", self.preset_sig)
        return update_checkpoint_progress(self.source_path, self.checkpoint_dir, **kwargs)

    def mark_stage(self, stage_name: str, **kwargs: Any) -> dict | None:
        """Отмечает этап как завершённый."""
        return self.update(completed_stage=stage_name, **kwargs)

    def append_edits(self, edits: list[Any], **kwargs: Any) -> dict | None:
        """Добавляет правки офлайн-этапов."""
        return self.update(append_edits=edits, **kwargs)

    def merge_auto_dictionary(self, names: list[str], **kwargs: Any) -> dict | None:
        """Объединяет автословарь книги с новыми именами."""
        return self.update(auto_dictionary=names, replace_auto_dictionary=False, **kwargs)

    def add_usage(self, usage_delta: dict, **kwargs: Any) -> dict | None:
        """Накопленно прибавляет статистику токенов/стоимости."""
        return self.update(usage_delta=usage_delta, **kwargs)

    def update_batches(self, **kwargs: Any) -> dict | None:
        """Обновляет прогресс по порциям/чанкам."""
        return self.update(**kwargs)

    def snapshot_path(self, stage_name: str = DEFAULT_SNAPSHOT_STAGE) -> Path:
        """Путь снапшота для указанного этапа."""
        return get_checkpoint_snapshot_path(
            self.source_path,
            stage_name,
            checkpoint_dir=self.checkpoint_dir,
            preset_sig=self.preset_sig,
        )

    def save_snapshot(
        self,
        stage_name: str,
        xml_text_or_bytes: str | bytes | bytearray,
        *,
        update_metadata: bool = True,
    ) -> Path | None:
        """Атомарно сохраняет снапшот XML/байтов документа."""
        return save_checkpoint_snapshot(
            self.source_path,
            stage_name,
            xml_text_or_bytes,
            checkpoint_dir=self.checkpoint_dir,
            preset_sig=self.preset_sig,
            update_metadata=update_metadata,
        )

    def load_snapshot(
        self,
        stage_name: str | None = None,
        *,
        as_text: bool = True,
    ) -> str | bytes | None:
        """Читает снапшот документа (строкой по умолчанию)."""
        return load_checkpoint_snapshot(
            self.source_path,
            stage_name,
            checkpoint_dir=self.checkpoint_dir,
            preset_sig=self.preset_sig,
            as_text=as_text,
        )

    def validate(
        self,
        payload: dict | None = None,
        *,
        mode: str | None = None,
        preprocess_fingerprint: str | None = None,
        settings_fingerprint: str | None = None,
        require_fingerprint: bool = False,
        max_age_days: float | None = DEFAULT_CHECKPOINT_TTL_DAYS,
    ) -> bool:
        """Проверяет валидность Resume для данного исходника и настроек."""
        if payload is None:
            return self.load(
                mode,
                preprocess_fingerprint=preprocess_fingerprint,
                settings_fingerprint=settings_fingerprint,
                require_fingerprint=require_fingerprint,
                max_age_days=max_age_days,
            ) is not None
        return validate_checkpoint_resume(
            self.source_path,
            payload,
            mode=mode,
            preset_sig=self.preset_sig,
            preprocess_fingerprint=preprocess_fingerprint,
            settings_fingerprint=settings_fingerprint,
            require_fingerprint=require_fingerprint,
            max_age_days=max_age_days,
        )

    def clear(self) -> None:
        """Удаляет чекпоинт и связанные снапшоты."""
        clear_proofread_checkpoint(
            self.source_path,
            checkpoint_dir=self.checkpoint_dir,
            preset_sig=self.preset_sig,
        )
