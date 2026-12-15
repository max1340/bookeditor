/* Модуль utils.js — выделен из прежнего app.js без изменения поведения (no build step). */
"use strict";

import { createEmptyProcTelemetry, state } from "./state.js";

export const STAGE_ORDER = ["encoding", "structure", "ocr", "headings", "metadata", "proofread", "save"];

export function resolveDoneStageStates(payload) {
  const p = payload && typeof payload === "object" ? payload : null;
  if (!p) return null;
  const rawStates = p.stage_states && typeof p.stage_states === "object" ? p.stage_states : null;
  if (rawStates && Object.keys(rawStates).length > 0) {
    return { ...rawStates };
  }
  const completed = Array.isArray(p.completed_stages)
    ? p.completed_stages.filter((s) => s != null && String(s).trim() !== "").map(String)
    : [];
  if (completed.length > 0) {
    const completedSet = new Set(completed);
    const result = {};
    for (const sid of STAGE_ORDER) {
      result[sid] = completedSet.has(sid) ? "done" : "skipped";
    }
    for (const sid of completed) {
      if (!(sid in result)) result[sid] = "done";
    }
    return result;
  }
  if (p.status === "done") {
    const result = {};
    for (const sid of STAGE_ORDER) result[sid] = "done";
    return result;
  }
  return null;
}

export function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function formatTimer(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
}

export function formatEtaRu(seconds) {
  if (seconds == null || !Number.isFinite(Number(seconds))) return "расчёт…";
  const sec = Math.max(0, Math.round(Number(seconds)));
  if (sec < 5) return "~менее 5 сек";
  if (sec < 60) return `~${sec} сек`;
  const mins = Math.floor(sec / 60);
  const remS = sec % 60;
  if (mins < 60) return `~${mins} мин ${String(remS).padStart(2, "0")} сек`;
  const hrs = Math.floor(mins / 60);
  const remM = mins % 60;
  return `~${hrs} ч ${String(remM).padStart(2, "0")} мин`;
}

export function formatSpacedInt(n) {
  const v = Math.max(0, Math.round(Number(n) || 0));
  return v.toLocaleString("ru-RU");
}

export function formatTokensCompact(n) {
  const v = Math.max(0, Math.round(Number(n) || 0));
  if (v < 1000) return String(v);
  if (v < 1000000) {
    const k = v / 1000;
    const s = v >= 10000 ? k.toFixed(0) : k.toFixed(1).replace(/\.0$/, "");
    return `${s}k`;
  }
  return `${(v / 1000000).toFixed(2).replace(/\.?0+$/, "")}M`;
}

export function formatCostUsdShort(costUsd, isLocal = false) {
  if (isLocal) return "$0.00";
  if (costUsd == null || Number.isNaN(Number(costUsd))) return "";
  const v = Number(costUsd);
  if (v <= 0) return "$0.00";
  if (v < 0.0001) return "<$0.0001";
  if (v < 0.01) return `$${v.toFixed(4)}`;
  if (v < 0.10) return `$${v.toFixed(3)}`;
  return `$${v.toFixed(2)}`;
}

export function formatRateNumber(val) {
  const v = Number(val);
  if (!Number.isFinite(v)) return "";
  if (v === 0) return "0.00";
  if (v < 0.1) return v.toFixed(3).replace(/0+$/, "").replace(/\.$/, "");
  return v.toFixed(2);
}

export function formatPriceRateRu(pricing) {
  if (!pricing) return "Тариф не определён — после запуска покажем расход токенов";
  if (pricing.is_local) return "Локально · бесплатно ($0.00 / 1M)";
  const inR = pricing.input_per_1m;
  const outR = pricing.output_per_1m;
  if (inR == null || outR == null) return "Тариф неизвестен — покажем расход токенов";
  if (Number(inR) === 0 && Number(outR) === 0) return "Бесплатный тариф · $0.00 / 1M";
  return `Тариф: $${formatRateNumber(inR)} вход / $${formatRateNumber(outR)} выход за 1M токенов`;
}

export function formatUsageInline(u) {
  if (!u || !Number(u.total_tokens || 0)) return "";
  const tokStr = formatTokensCompact(u.total_tokens);
  const costStr = formatCostUsdShort(u.cost_usd, Boolean(u.is_local));
  if (!costStr) return `${tokStr} ток`;
  const prefix = u.estimated && !u.is_local ? "~" : "";
  return `${tokStr} ток · ${prefix}${costStr}`;
}

export function formatUsageDetailedRu(u) {
  if (!u || !Number(u.total_tokens || 0)) return "Ожидание первого ответа…";
  const parts = [
    `Вход ${formatTokensCompact(u.prompt_tokens || 0)}`,
    `Выход ${formatTokensCompact(u.completion_tokens || 0)}`,
  ];
  if (Number(u.cached_tokens || 0) > 0) {
    parts.push(`Кэш ${formatTokensCompact(u.cached_tokens)}`);
  }
  if (Number(u.reasoning_tokens || 0) > 0) {
    parts.push(`Рассуждения ${formatTokensCompact(u.reasoning_tokens)}`);
  }
  const costStr = u.is_local
    ? "$0.00 (локально)"
    : (formatCostUsdShort(u.cost_usd, false) || "тариф неизвестен");
  const prefix = u.estimated && !u.is_local && u.cost_usd != null ? "~" : "";
  parts.push(`${prefix}${costStr}`);
  return parts.join(" · ");
}

export function formatPctDisplay(pctExact, pctInt) {
  const t = state.procTelemetry || createEmptyProcTelemetry();
  const val = pctExact != null ? Number(pctExact) : Number(pctInt || 0);
  if (t.batchTotal >= 8 && val > 0 && val < 99.95) {
    return `${val.toFixed(1)}%`;
  }
  return `${Math.round(pctInt != null ? Number(pctInt) : val)}%`;
}

export function formatFileSize(bytes) {
  const b = Number(bytes || 0);
  if (!b || b < 0) return "";
  if (b < 1024) return `${b} Б`;
  if (b < 1024 * 1024) return `${Math.round(b / 1024)} КБ`;
  return `${(b / (1024 * 1024)).toFixed(1)} МБ`;
}

export function formatShortModelName(raw) {
  const s = String(raw || "").trim();
  if (!s) return "Подключено";
  let tail = s.includes("/") ? s.split("/").pop() : s;
  tail = tail
    .replace(/-(?:A\d+B|AD|IQ\d+\w*|Q\d+\w*|GGUF|Instruct|Chat|Preview|FP\d+|BF\d+)$/i, "")
    .replace(/-(?:A\d+B|AD|IQ\d+\w*|Q\d+\w*|GGUF|Instruct|Chat)(?=-|$)/gi, "")
    .replace(/-(\d+[bB])$/, " $1")
    .trim();
  if (!tail) tail = s.split("/").pop() || s;
  const maxLen = 28;
  if (tail.length <= maxLen) return tail;
  const suffixMatch = tail.match(/([-_.](?:\d{2,4}|v\d+(?:\.\d+)*)(?::[a-z]+)?|:[a-z]+)$/i);
  const suffix = suffixMatch ? suffixMatch[1] : "";
  const base = suffix ? tail.slice(0, -suffix.length) : tail;
  const budget = Math.max(8, maxLen - suffix.length);
  if (base.length <= budget) return tail;
  const cut = base.slice(0, Math.max(1, budget - 1)).replace(/[-_.\s]+$/, "");
  return `${cut}…${suffix}`;
}

const AUTHOR_PLACEHOLDER_PHRASES = new Set([
  "unknown",
  "неизвестен",
  "неизвестно",
  "неизвестный",
  "неизвестная",
  "неизвестный автор",
  "неизвестно кто",
  "n/a",
  "na",
  "none",
  "null",
  "без автора",
  "-",
  "—",
  "–",
]);

const AUTHOR_PLACEHOLDER_TOKENS = new Set([
  "unknown",
  "неизвестен",
  "неизвестно",
  "неизвестный",
  "неизвестная",
  "неизвестное",
  "неизвестные",
  "n/a",
  "na",
  "none",
  "null",
  "без",
  "автора",
  "-",
  "—",
  "–",
]);

export function normalizeAuthorDisplay(author) {
  const clean = String(author == null ? "" : author).replace(/\s+/g, " ").trim();
  if (!clean) return "Без автора";
  const lower = clean.toLowerCase();
  if (AUTHOR_PLACEHOLDER_PHRASES.has(lower)) return "Без автора";
  const tokens = lower
    .split(/[\s,;()"'«»]+/)
    .map((t) => t.replace(/^[.:!?_\[\]{}]+|[.:!?_\[\]{}]+$/g, ""))
    .filter(Boolean);
  if (!tokens.length) return "Без автора";
  if (tokens.every((t) => AUTHOR_PLACEHOLDER_TOKENS.has(t))) return "Без автора";
  return clean;
}

export function normalizeAuthorParts(first, last) {
  return normalizeAuthorDisplay([first, last].filter(Boolean).join(" "));
}

export function normalizeAuthorField(value) {
  if (normalizeAuthorDisplay(value) === "Без автора") return "";
  return String(value).trim();
}

export function computeBookInitials(title, author, fallbackName) {
  const src = String(title || author || fallbackName || "К").replace(/[«»"'()[\]._-]+/g, " ").trim();
  const words = src.split(/\s+/).filter(Boolean);
  if (words.length >= 2) {
    return (words[0][0] + words[1][0]).toUpperCase();
  }
  return (words[0] || "К").slice(0, 2).toUpperCase();
}

export function pluralRu(n, one, few, many) {
  const abs = Math.abs(Math.trunc(Number(n) || 0));
  const mod100 = abs % 100;
  const mod10 = abs % 10;
  if (mod100 >= 11 && mod100 <= 14) return many;
  if (mod10 === 1) return one;
  if (mod10 >= 2 && mod10 <= 4) return few;
  return many;
}

export function normalizeDateMs(value) {
  if (value == null || value === "") return null;
  const text = String(value).trim();
  if (!text) return null;
  if (typeof value === "number" || /^\d+(?:\.\d+)?$/.test(text)) {
    const n = Number(value);
    if (!Number.isFinite(n) || n <= 0) return null;
    return n < 1e11 ? Math.round(n * 1000) : Math.round(n);
  }
  const parsed = new Date(text);
  const ms = parsed.getTime();
  return Number.isNaN(ms) ? null : ms;
}

export function formatLibDate(value) {
  const ms = normalizeDateMs(value);
  if (ms == null) return "";
  const d = new Date(ms);
  const dd = String(d.getDate()).padStart(2, "0");
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const yyyy = d.getFullYear();
  return `${dd}.${mm}.${yyyy}`;
}

export function ruPlural(n, one, few, many) {
  const m10 = n % 10, m100 = n % 100;
  if (m10 === 1 && m100 !== 11) return one;
  if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return few;
  return many;
}

export function classifyLogLine(rawLine) {
  const s = String(rawLine || "");
  const m = s.match(/^\s*\[(INFO|WARN|WARNING|ERROR|OK)\]\s*(.*)$/i);
  if (m) {
    const tag = m[1].toUpperCase();
    const lvl = (tag === "WARN" || tag === "WARNING") ? "warning"
      : tag === "ERROR" ? "error" : "info";
    return {
      lvl,
      tag: lvl === "warning" ? "WARN" : lvl === "error" ? "ERROR" : "INFO",
      msg: m[2],
    };
  }
  if (/\bошибк|\berror\b/i.test(s)) return { lvl: "error", tag: "ERROR", msg: s };
  if (/\bпредупр|\bwarning\b/i.test(s)) return { lvl: "warning", tag: "WARN", msg: s };
  return { lvl: "info", tag: "INFO", msg: s };
}

export function formatDurationHuman(secVal) {
  const sNum = Number(secVal || 0);
  if (!Number.isFinite(sNum) || sNum <= 0) return "—";
  if (sNum < 10) return `${sNum.toFixed(1)} с`;
  const total = Math.round(sNum);
  if (total < 60) return `${total} с`;
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  if (mins < 60) return secs ? `${mins} мин ${secs} с` : `${mins} мин`;
  const hrs = Math.floor(mins / 60);
  const remM = mins % 60;
  return remM ? `${hrs} ч ${remM} мин` : `${hrs} ч`;
}

export function formatSaveModeRu(mode) {
  if (mode === "library") return "Библиотека книг";
  if (mode === "overwrite") return "Перезаписать (.bak)";
  if (mode === "sidecar") return "Рядом (_fixed.fb2)";
  return mode || "—";
}

export function formatProofreadModeRu(mode, usedAi) {
  if (!usedAi) return "Базовая очистка (без ИИ)";
  if (mode === "full") return "Полная (все абзацы + двойная проверка)";
  if (mode === "smart") return "Умная (предфильтр)";
  return "Только структура / метаданные с ИИ";
}
