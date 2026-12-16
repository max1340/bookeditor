# -*- coding: utf-8 -*-
"""Пользовательские настройки списка моделей: закреплённые и скрытые.

Хранение (ключ настроек ``model_prefs``)::

    {"<provider_id>": {"pinned": [ids], "hidden": [ids]}}

Каталог (``catalog.annotate_recommended``) остаётся источником «рекомендованных
по умолчанию»; выбор пользователя накладывается поверх чистой функцией
:func:`apply_model_prefs`. Тот же алгоритм повторён во фронтенде
(``frontend/js/model_prefs.js``), паритет проверяется тестом.

Модуль чистый: без webview/clr/tkinter/HTTP.
"""

from __future__ import annotations

from .catalog import PROVIDER_ORDER, make_catalog_item

MAX_IDS_PER_PROVIDER = 100
MAX_MODEL_ID_LEN = 200


def _clean_id_list(raw, *, exclude: set[str] | None = None) -> list[str]:
    """Только строки, без пустых и слишком длинных, без дублей; порядок сохраняется."""
    out: list[str] = []
    if not isinstance(raw, list):
        return out
    seen: set[str] = set(exclude or ())
    for val in raw:
        if not isinstance(val, str):
            continue
        mid = val.strip()
        if not mid or len(mid) > MAX_MODEL_ID_LEN or mid in seen:
            continue
        seen.add(mid)
        out.append(mid)
        if len(out) >= MAX_IDS_PER_PROVIDER:
            break
    return out


def sanitize_provider_prefs(raw) -> dict:
    """Настройки одного провайдера: ``{"pinned": [...], "hidden": [...]}``.

    Модель не может быть одновременно закреплённой и скрытой: закрепление
    приоритетнее, такой id убирается из ``hidden``.
    """
    src = raw if isinstance(raw, dict) else {}
    pinned = _clean_id_list(src.get("pinned"))
    hidden = _clean_id_list(src.get("hidden"), exclude=set(pinned))
    return {"pinned": pinned, "hidden": hidden}


def is_empty_provider_prefs(prefs) -> bool:
    p = prefs if isinstance(prefs, dict) else {}
    return not p.get("pinned") and not p.get("hidden")


def sanitize_model_prefs(raw) -> dict:
    """Весь ключ ``model_prefs``: известные провайдеры, пустые записи отбрасываются."""
    out: dict[str, dict] = {}
    if not isinstance(raw, dict):
        return out
    for pid_raw, val in raw.items():
        if not isinstance(pid_raw, str) or not isinstance(val, dict):
            continue
        pid = pid_raw.strip().lower()
        if pid not in PROVIDER_ORDER or pid in out:
            continue
        clean = sanitize_provider_prefs(val)
        if is_empty_provider_prefs(clean):
            continue
        out[pid] = clean
    return out


def get_provider_prefs(model_prefs, provider_id: str) -> dict:
    """Настройки провайдера из ``settings["model_prefs"]`` (всегда очищенные)."""
    src = model_prefs if isinstance(model_prefs, dict) else {}
    pid = str(provider_id or "").strip().lower()
    return sanitize_provider_prefs(src.get(pid))


def make_custom_model_item(model_id: str, *, is_local: bool = False) -> dict:
    """Строка для закреплённой модели, которой нет в каталоге провайдера («Своя»)."""
    item = make_catalog_item(
        model_id,
        input_per_1m=0.0 if is_local else None,
        output_per_1m=0.0 if is_local else None,
        price_source="local" if is_local else "custom",
        is_local=is_local,
    )
    item["custom"] = True
    return item


def apply_model_prefs(items, prefs=None, *, query: str = "", is_local: bool = False) -> dict:
    """Раскладывает каталог провайдера по группам с учётом выбора пользователя.

    Возвращает ``{"pinned": [...], "recommended": [...], "all": [...]}``; каждая
    модель попадает ровно в одну группу:

    - ``pinned`` — в порядке закрепления; модели вне каталога добавляются
      строкой с ``custom=True`` («Своя»);
    - ``recommended`` — рекомендованные каталогом (``rec_key``), без скрытых и
      закреплённых, по ``rec_order``;
    - ``all`` — остальные модели в порядке каталога; скрытые рекомендованные
      остаются здесь с пометкой ``rec_hidden=True``.

    При ``query`` группы не строятся: всё попадает в ``all`` (сначала свои
    закреплённые модели, затем каталог в исходном порядке), с теми же пометками.
    При пустых ``prefs`` результат совпадает с прежней раскладкой
    «рекомендуемые сверху, остальные ниже».
    """
    p = sanitize_provider_prefs(prefs)
    pinned_ids = p["pinned"]
    pinned_set = set(pinned_ids)
    hidden_set = set(p["hidden"])

    catalog: list[dict] = []
    by_id: dict[str, dict] = {}
    for it in items or []:
        if not isinstance(it, dict):
            continue
        mid = str(it.get("id") or "").strip()
        if not mid or mid in by_id:
            continue
        row = dict(it)
        row.pop("pinned", None)
        row.pop("pin_order", None)
        row.pop("rec_hidden", None)
        row.pop("custom", None)
        if mid in pinned_set:
            row["pinned"] = True
            row["pin_order"] = pinned_ids.index(mid)
        if row.get("rec_key") and mid in hidden_set:
            row["rec_hidden"] = True
        by_id[mid] = row
        catalog.append(row)

    pinned_rows: list[dict] = []
    for order, mid in enumerate(pinned_ids):
        row = by_id.get(mid)
        if row is None:
            row = make_custom_model_item(mid, is_local=is_local)
            row["pinned"] = True
            row["pin_order"] = order
        pinned_rows.append(row)

    q = str(query or "").strip().lower()
    if q:
        def _match(row: dict) -> bool:
            return q in f"{row.get('id') or ''} {row.get('name') or ''}".lower()

        flat = [r for r in pinned_rows if r.get("custom") and _match(r)]
        flat.extend(r for r in catalog if _match(r))
        return {"pinned": [], "recommended": [], "all": flat}

    recommended = sorted(
        (
            r for r in catalog
            if r.get("rec_key") and not r.get("rec_hidden") and not r.get("pinned")
        ),
        key=lambda r: _num(r.get("rec_order")),
    )
    rec_ids = {r["id"] for r in recommended}
    rest = [r for r in catalog if not r.get("pinned") and r["id"] not in rec_ids]
    return {"pinned": pinned_rows, "recommended": recommended, "all": rest}


def _num(val) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return 0.0
