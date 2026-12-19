/* Модуль utils.js — выделен из прежнего app.js без изменения поведения (no build step). */
"use strict";

import { createEmptyProcTelemetry, state } from "./state.js";
import { TERMS, formatBytesRu, formatDurationRu } from "./messages.js";
import { getLang, t } from "./i18n.js";

export const STAGE_ORDER = ["encoding", "structure", "ocr", "headings", "metadata", "proofread", "save"];

export const libraryFilters = {
  done: e => e.status === "done" && !e.is_processing && !e.is_draft && !e.unsaved
    && Number(e.pending_review_count || 0) === 0
    && Boolean(e.saved_current ?? (e.file_saved || e.output_exists)),
  draft: e => e.status === "done" && !e.is_processing && Boolean(e.is_draft),
  stopped: e => e.status !== "done",
  review: e => Number(e.pending_review_count || 0) > 0,
};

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
  if (seconds == null || !Number.isFinite(Number(seconds))) return t("proc.etaCalc");
  const sec = Math.max(0, Math.round(Number(seconds)));
  const isEn = getLang() === "en";
  if (sec < 5) return isEn ? "~under 5s" : "~менее 5 сек";
  if (sec < 60) return isEn ? `~${sec}s` : `~${sec} сек`;
  const mins = Math.floor(sec / 60);
  const remS = sec % 60;
  if (mins < 60) {
    return isEn
      ? `~${mins}m ${String(remS).padStart(2, "0")}s`
      : `~${mins} мин ${String(remS).padStart(2, "0")} сек`;
  }
  const hrs = Math.floor(mins / 60);
  const remM = mins % 60;
  return isEn
    ? `~${hrs}h ${String(remM).padStart(2, "0")}m`
    : `~${hrs} ч ${String(remM).padStart(2, "0")} мин`;
}

export function formatSpacedInt(n) {
  const v = Math.max(0, Math.round(Number(n) || 0));
  return v.toLocaleString(getLang() === "en" ? "en-US" : "ru-RU");
}

export function formatTokensCompact(n) {
  const v = Math.max(0, Math.round(Number(n) || 0));
  const sep = getLang() === "en" ? "." : ",";
  if (v < 1000) return String(v);
  if (v < 1000000) {
    const k = v / 1000;
    const s = v >= 10000 ? k.toFixed(0) : k.toFixed(1).replace(/\.0$/, "").replace(".", sep);
    return `${s}k`;
  }
  return `${(v / 1000000).toFixed(2).replace(/\.?0+$/, "").replace(".", sep)}M`;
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
  if (!pricing) return t("fmt.rateUndefined");
  if (pricing.is_local) return t("fmt.rateLocal");
  const inR = pricing.input_per_1m;
  const outR = pricing.output_per_1m;
  if (inR == null || outR == null) return t("fmt.rateUnknown");
  if (Number(inR) === 0 && Number(outR) === 0) return t("fmt.rateFree");
  return t("fmt.ratePaid", { inRate: formatRateNumber(inR), outRate: formatRateNumber(outR) });
}

export function formatUsageInline(u) {
  if (!u || !Number(u.total_tokens || 0)) return "";
  const tokStr = formatTokensCompact(u.total_tokens);
  const tokUnit = t("fmt.tokShort");
  const costStr = formatCostUsdShort(u.cost_usd, Boolean(u.is_local));
  if (!costStr) return `${tokStr} ${tokUnit}`;
  const prefix = u.estimated && !u.is_local ? "~" : "";
  return `${tokStr} ${tokUnit} · ${prefix}${costStr}`;
}

export function formatUsageDetailedRu(u) {
  if (!u || !Number(u.total_tokens || 0)) return t("fmt.usageWaiting");
  const parts = [
    t("fmt.usageIn", { n: formatTokensCompact(u.prompt_tokens || 0) }),
    t("fmt.usageOut", { n: formatTokensCompact(u.completion_tokens || 0) }),
  ];
  if (Number(u.cached_tokens || 0) > 0) {
    parts.push(t("fmt.usageCache", { n: formatTokensCompact(u.cached_tokens) }));
  }
  if (Number(u.reasoning_tokens || 0) > 0) {
    parts.push(t("fmt.usageReasoning", { n: formatTokensCompact(u.reasoning_tokens) }));
  }
  const costStr = u.is_local
    ? t("fmt.usageLocal")
    : (formatCostUsdShort(u.cost_usd, false) || t("fmt.usageRateUnknown"));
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
  // Один источник правды: процент берём из того же значения, что рисует полоса.
  // Целое lastPct держит максимум по всей очереди и мог остаться от прошлой книги.
  return `${Math.round(pctExact != null ? val : Number(pctInt || 0))}%`;
}

export function formatFileSize(bytes) {
  return formatBytesRu(bytes);
}

export function formatShortModelName(raw) {
  const s = String(raw || "").trim();
  if (!s) return t("ai.defaultConnected");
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
  "unknown author",
  "no author",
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
  "author",
  "no",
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

export function isPlaceholderAuthor(author) {
  const clean = String(author == null ? "" : author).replace(/\s+/g, " ").trim();
  if (!clean) return true;
  const lower = clean.toLowerCase();
  if (AUTHOR_PLACEHOLDER_PHRASES.has(lower)) return true;
  const tokens = lower
    .split(/[\s,;()"'«»]+/)
    .map((x) => x.replace(/^[.:!?_\[\]{}]+|[.:!?_\[\]{}]+$/g, ""))
    .filter(Boolean);
  if (!tokens.length) return true;
  return tokens.every((tok) => AUTHOR_PLACEHOLDER_TOKENS.has(tok));
}

export function normalizeAuthorDisplay(author) {
  const clean = String(author == null ? "" : author).replace(/\s+/g, " ").trim();
  if (isPlaceholderAuthor(clean)) return t("lib.unknownAuthor");
  return clean;
}

export function normalizeAuthorParts(first, last) {
  return normalizeAuthorDisplay([first, last].filter(Boolean).join(" "));
}

export function normalizeAuthorField(value) {
  if (isPlaceholderAuthor(value)) return "";
  return String(value).trim();
}

export function computeBookInitials(title, author, fallbackName) {
  const fallback = getLang() === "en" ? "B" : "К";
  const src = String(title || author || fallbackName || fallback).replace(/[«»"'()[\]._-]+/g, " ").trim();
  const words = src.split(/\s+/).filter(Boolean);
  if (words.length >= 2) {
    return (words[0][0] + words[1][0]).toUpperCase();
  }
  return (words[0] || fallback).slice(0, 2).toUpperCase();
}

// Оттенок типографской обложки: стабильный по названию (первая непустая строка), 0..7.
export function coverTone(...parts) {
  const s = String(parts.find((p) => p && String(p).trim()) || "");
  let h = 0;
  for (let i = 0; i < s.length; i += 1) h = (h * 31 + s.charCodeAt(i)) >>> 0;
  return h % 8;
}

// Единая типографская обложка для книг без настоящей картинки (только отображение, в файл не пишется).
// Внутренности: автор · правка-линия · название · монограмма; что видно — решает размер (CSS, см. .typo-cover).
export function typoCoverInner({ title, author, initials, mark, monoCls = "", titleCls = "" } = {}) {
  const esc = escapeHtml;
  const au = author && !isPlaceholderAuthor(author) ? String(author) : "";
  return `<span class="tc-author">${esc(au)}</span>`
    + `<span class="tc-mono ${monoCls}">${esc(initials || "")}</span>`
    + `<span class="tc-title ${titleCls}">${esc(title || "")}</span>`
    + (mark ? `<span class="tc-mark">${esc(mark)}</span>` : "");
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

/**
 * Снимает отметку выбора с книг, которые только что стали «готово»
 * (статус сменился на done с момента прошлого вызова), чтобы следующий запуск
 * не обрабатывал их повторно. Книги, уже готовые при первом появлении, и ручные
 * повторные отметки пользователя не трогаются. Мутирует checked и prevStatuses.
 */
export function uncheckNewlyDone(queue, prevStatuses, checked) {
  for (const it of queue || []) {
    if (!it || !it.id) continue;
    const prev = prevStatuses.get(it.id);
    if (prev !== undefined && prev !== "done" && it.status === "done") checked.delete(it.id);
    prevStatuses.set(it.id, it.status);
  }
  for (const id of Array.from(prevStatuses.keys())) {
    if (!(queue || []).some((x) => x && x.id === id)) prevStatuses.delete(id);
  }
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
  return getLang() === "en" ? `${mm}/${dd}/${yyyy}` : `${dd}.${mm}.${yyyy}`;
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
  return formatDurationRu(secVal);
}

// suffix — окончание файла «рядом»: "_fixed.fb2" по умолчанию, "_fixed.epub" для других форматов
export function formatSaveModeRu(mode, suffix = "_fixed.fb2") {
  if (mode === "library") return t("fmt.saveLibrary");
  if (mode === "overwrite") return t("fmt.saveOverwrite");
  if (mode === "sidecar") return t("fmt.saveSidecar", { suffix });
  return mode || "—";
}

export function formatProofreadModeRu(mode, usedAi) {
  if (!usedAi) return TERMS.scenarioTypoOnlyNoAi;
  if (mode === "full") return t("fmt.modeFull");
  if (mode === "smart") return t("fmt.modeSmart");
  return t("fmt.modeMetaOnly");
}
