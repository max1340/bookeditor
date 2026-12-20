/* Модуль queueprogress.js — чистая логика очереди: порядок книг и прогресс запуска.
   Без DOM и без импортов, чтобы проверять node-тестом (studio_v2/tests/queue_progress.mjs). */
"use strict";

/** Группы порядка очереди (меньше — выше в списке). */
export const QUEUE_GROUP = { review: 0, active: 1, attention: 2, queued: 3, draft: 4, done: 5 };

function num(v) {
  const n = Number(v);
  return Number.isFinite(n) ? n : 0;
}

function clampPct(v) {
  return Math.max(0, Math.min(100, Math.round(num(v))));
}

/**
 * Фаза книги для списка и поповера.
 * review — готова, но есть непринятые спорные правки; paused — идёт, но ждёт лимит провайдера;
 * partial — готова, но ИИ отработал не полностью (можно повторить); stopped — остановлена/есть чекпоинт.
 */
export function bookPhase(it, pausedIds = null) {
  if (!it) return "queued";
  const paused = pausedIds && typeof pausedIds.has === "function" && pausedIds.has(it.id);
  if (it.status === "running") return paused ? "paused" : "running";
  if (it.status === "done") {
    if (num(it.pending_review_count) > 0) return "review";
    const o = it.ai_outcome;
    if (o && o.can_retry_ai) return "partial";
    return "done";
  }
  if (it.status === "error") return "error";
  if (it.status === "stopped" || it.has_checkpoint) return "stopped";
  return "queued";
}

const PHASE_GROUP = {
  review: QUEUE_GROUP.review,
  running: QUEUE_GROUP.active,
  paused: QUEUE_GROUP.active,
  error: QUEUE_GROUP.attention,
  partial: QUEUE_GROUP.attention,
  stopped: QUEUE_GROUP.attention,
  queued: QUEUE_GROUP.queued,
  done: QUEUE_GROUP.done,
};

export function queueGroup(it) {
  const phase = bookPhase(it);
  if (phase === "done" && (it.finalized === false || it.unsaved)) return QUEUE_GROUP.draft;
  return PHASE_GROUP[phase];
}

/** Ключи групп в порядке показа и группа по умолчанию свёрнутых. */
export const QUEUE_GROUP_KEYS = ["review", "active", "attention", "queued", "draft", "done"];
export const DEFAULT_COLLAPSED_GROUPS = ["done"];

export function queueGroupKey(it) {
  return QUEUE_GROUP_KEYS[queueGroup(it)];
}

/** Разбивает уже отсортированный список на непустые группы: [{key, items}]. */
export function groupQueueItems(sortedItems) {
  const map = new Map();
  for (const it of sortedItems || []) {
    const key = queueGroupKey(it);
    if (!map.has(key)) map.set(key, []);
    map.get(key).push(it);
  }
  return QUEUE_GROUP_KEYS.filter((k) => map.has(k)).map((key) => ({ key, items: map.get(key) }));
}

/** Порядок очереди: «auto» — по группе, внутри группы — порядок добавления; «added» — как есть. */
export function sortQueueItems(items, mode = "auto") {
  const list = Array.isArray(items) ? items.slice() : [];
  if (mode !== "auto") return list;
  return list
    .map((it, idx) => ({ it, idx, g: queueGroup(it) }))
    .sort((a, b) => (a.g - b.g) || (a.idx - b.idx))
    .map((x) => x.it);
}

/** Процент ИМЕННО этой книги (0..100). */
export function bookPct(it) {
  if (!it) return 0;
  if (it.status === "done") return 100;
  if (it.status === "running") return clampPct(it.item_pct ?? it.progress_pct ?? 0);
  return clampPct(it.checkpoint_pct ?? it.item_pct ?? 0);
}

/** Книги текущего запуска (в порядке очереди). */
export function runBooks(queue) {
  return (Array.isArray(queue) ? queue : []).filter((x) => x && (x.in_current_run || x.status === "running"));
}

const FINISHED = new Set(["done", "review", "partial", "error"]);

/**
 * Сводка запуска. pct — общий процент всех книг запуска: берём серверный run_pct, если он есть,
 * иначе среднее по книгам (завершённые = 100).
 */
export function runSummary(queue, { pausedIds = null, serverPct = null } = {}) {
  const books = runBooks(queue);
  const rows = books.map((it) => {
    const phase = bookPhase(it, pausedIds);
    return { id: it.id, phase, pct: FINISHED.has(phase) ? (phase === "error" ? bookPct({ ...it, status: "running" }) : 100) : bookPct(it) };
  });
  const total = rows.length;
  const done = rows.filter((r) => FINISHED.has(r.phase)).length;
  const avg = total
    ? rows.reduce((s, r) => s + (r.phase === "error" ? 100 : r.pct), 0) / total
    : 0;
  const pct = serverPct != null && Number.isFinite(Number(serverPct)) ? clampPct(serverPct) : clampPct(avg);
  const paused = rows.some((r) => r.phase === "paused");
  return { rows, total, done, pct, paused };
}

/** Процент не должен идти назад внутри одного запуска. */
export function monotonicPct(prev, next) {
  return Math.max(clampPct(prev), clampPct(next));
}

/**
 * Оценка остатка. Серверная оценка появляется только после первой завершённой порции, поэтому
 * без неё считаем по скорости: после 15 с и 2% общего прогресса. На паузе по лимиту — отдельный вид.
 */
export function estimateRunEta({ elapsedSec = 0, runPct = 0, serverEtaSec = null, paused = false } = {}) {
  const srv = num(serverEtaSec);
  if (srv > 0) return { kind: "value", sec: Math.round(srv), source: "server" };
  const p = clampPct(runPct);
  if (p >= 100) return { kind: "value", sec: 0, source: "client" };
  if (paused) return { kind: "paused" };
  if (num(elapsedSec) >= 15 && p >= 2) {
    return { kind: "value", sec: Math.max(1, Math.round(num(elapsedSec) * (100 - p) / p)), source: "client" };
  }
  return { kind: "calc" };
}

/** Строка паузы по лимиту (HTTP 429) в тексте фазы движка. */
export function isRateLimitDetail(text) {
  const s = String(text || "");
  return /\b429\b/.test(s) || /rate.?limit|лимит запрос/i.test(s);
}
