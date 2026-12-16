/* Модуль model_prefs.js — закреплённые и скрытые модели (чистые функции, без DOM).
 *
 * Повторяет app/core/providers/model_prefs.py: тот же санитайзер и та же раскладка
 * по группам «Закреплённые» / «Рекомендуемые» / «Все модели». Паритет с Python
 * проверяет tests/test_model_prefs.py (через tests/model_prefs_cases.mjs).
 */
"use strict";

export const MAX_IDS_PER_PROVIDER = 100;
export const MAX_MODEL_ID_LEN = 200;

function cleanIdList(raw, exclude = null) {
  const out = [];
  if (!Array.isArray(raw)) return out;
  const seen = new Set(exclude || []);
  for (const val of raw) {
    if (typeof val !== "string") continue;
    const mid = val.trim();
    if (!mid || mid.length > MAX_MODEL_ID_LEN || seen.has(mid)) continue;
    seen.add(mid);
    out.push(mid);
    if (out.length >= MAX_IDS_PER_PROVIDER) break;
  }
  return out;
}

/** Настройки одного провайдера: { pinned, hidden }; закрепление приоритетнее скрытия. */
export function sanitizeProviderPrefs(raw) {
  const src = raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {};
  const pinned = cleanIdList(src.pinned);
  const hidden = cleanIdList(src.hidden, pinned);
  return { pinned, hidden };
}

export function isEmptyProviderPrefs(prefs) {
  const p = prefs && typeof prefs === "object" ? prefs : {};
  return !(Array.isArray(p.pinned) && p.pinned.length) && !(Array.isArray(p.hidden) && p.hidden.length);
}

/** Настройки провайдера из settings.model_prefs (всегда очищенные). */
export function getProviderPrefs(settings, pid) {
  const all = settings && settings.model_prefs && typeof settings.model_prefs === "object" ? settings.model_prefs : {};
  return sanitizeProviderPrefs(all[String(pid || "").trim().toLowerCase()]);
}

export function makeCustomModelItem(modelId, isLocal = false) {
  return {
    id: modelId,
    name: modelId,
    input_per_1m: isLocal ? 0 : null,
    output_per_1m: isLocal ? 0 : null,
    context_length: null,
    price_source: isLocal ? "local" : "custom",
    is_local: Boolean(isLocal),
    custom: true,
  };
}

function num(val) {
  const n = Number(val);
  return Number.isFinite(n) ? n : 0;
}

/**
 * Раскладка каталога по группам с учётом выбора пользователя.
 * Возвращает { pinned, recommended, all }; каждая модель — ровно в одной группе.
 * При query группы не строятся: всё в all (свои закреплённые, затем каталог по порядку).
 */
export function applyModelPrefs(items, prefs, query = "", isLocal = false) {
  const p = sanitizeProviderPrefs(prefs);
  const pinnedSet = new Set(p.pinned);
  const hiddenSet = new Set(p.hidden);
  const catalog = [];
  const byId = new Map();
  for (const it of Array.isArray(items) ? items : []) {
    if (!it || typeof it !== "object") continue;
    const mid = String(it.id || "").trim();
    if (!mid || byId.has(mid)) continue;
    const row = { ...it };
    delete row.pinned;
    delete row.pin_order;
    delete row.rec_hidden;
    delete row.custom;
    if (pinnedSet.has(mid)) {
      row.pinned = true;
      row.pin_order = p.pinned.indexOf(mid);
    }
    if (row.rec_key && hiddenSet.has(mid)) row.rec_hidden = true;
    byId.set(mid, row);
    catalog.push(row);
  }

  const pinnedRows = p.pinned.map((mid, order) => {
    const found = byId.get(mid);
    if (found) return found;
    return { ...makeCustomModelItem(mid, isLocal), pinned: true, pin_order: order };
  });

  const q = String(query || "").trim().toLowerCase();
  if (q) {
    const match = (row) => (`${row.id || ""} ${row.name || ""}`).toLowerCase().includes(q);
    const flat = pinnedRows.filter((r) => r.custom && match(r)).concat(catalog.filter(match));
    return { pinned: [], recommended: [], all: flat };
  }

  const recommended = catalog
    .filter((r) => r.rec_key && !r.rec_hidden && !r.pinned)
    .sort((a, b) => num(a.rec_order) - num(b.rec_order));
  const recIds = new Set(recommended.map((r) => r.id));
  const rest = catalog.filter((r) => !r.pinned && !recIds.has(r.id));
  return { pinned: pinnedRows, recommended, all: rest };
}

// Переходы состояния (возвращают новые очищенные prefs, исходные не меняются)

export function prefsWithPinned(prefs, modelId, pinned) {
  const p = sanitizeProviderPrefs(prefs);
  const mid = String(modelId || "").trim();
  if (!mid) return p;
  if (pinned) {
    if (!p.pinned.includes(mid)) p.pinned.push(mid);
    p.hidden = p.hidden.filter((x) => x !== mid);
  } else {
    p.pinned = p.pinned.filter((x) => x !== mid);
  }
  return sanitizeProviderPrefs(p);
}

export function prefsWithHidden(prefs, modelId, hidden) {
  const p = sanitizeProviderPrefs(prefs);
  const mid = String(modelId || "").trim();
  if (!mid) return p;
  if (hidden) {
    p.pinned = p.pinned.filter((x) => x !== mid);
    if (!p.hidden.includes(mid)) p.hidden.push(mid);
  } else {
    p.hidden = p.hidden.filter((x) => x !== mid);
  }
  return sanitizeProviderPrefs(p);
}

/**
 * Проверка id для «Добавить модель…».
 * level: "error" — добавить нельзя; "warn" — можно, но модели нет в списке провайдера.
 */
export function validateCustomModelId(rawId, items, prefs) {
  const mid = String(rawId || "").trim();
  const p = sanitizeProviderPrefs(prefs);
  if (!mid) return { ok: false, level: "", id: "", message: "" };
  if (mid.length > MAX_MODEL_ID_LEN) {
    return { ok: false, level: "error", id: mid, message: `Слишком длинный id: не более ${MAX_MODEL_ID_LEN} символов.` };
  }
  if (p.pinned.includes(mid)) {
    return { ok: false, level: "error", id: mid, message: "Эта модель уже закреплена." };
  }
  if (p.pinned.length >= MAX_IDS_PER_PROVIDER) {
    return { ok: false, level: "error", id: mid, message: `Закрепить можно не более ${MAX_IDS_PER_PROVIDER} моделей.` };
  }
  const known = (Array.isArray(items) ? items : []).some((m) => m && String(m.id || "").trim() === mid);
  if (!known) {
    return { ok: true, level: "warn", id: mid, message: "Такой модели нет в списке провайдера. Её можно добавить, но проверьте id." };
  }
  return { ok: true, level: "", id: mid, message: "" };
}
