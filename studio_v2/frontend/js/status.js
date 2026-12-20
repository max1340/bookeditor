/* Модуль status.js — единый язык статусов: «метка состояния» и кольцо прогресса.
   Метка = иконка/кольцо 14px + текст цветом по смыслу; без заливки, рамки и точек. */
"use strict";

import { icon, progressRing, setRingProgress } from "./icons.js";
import { escapeHtml } from "./utils.js";
import { state } from "./state.js";
import { t } from "./i18n.js";
import { aiOutcomeShort, aiOutcomeTitle, isAiRetryable, itemAiOutcome } from "./aioutcome.js";

/**
 * Разметка метки состояния.
 * @param {{tone?: ""|"warn"|"err"|"review"|"ok", lead?: string, text: string, pct?: number|null, title?: string, cls?: string, style?: string}} o
 */
export function statusLabelHtml(o) {
  const tone = o.tone ? ` is-${o.tone}` : "";
  const extra = o.cls ? ` ${o.cls}` : "";
  const title = o.title ? ` title="${escapeHtml(o.title)}"` : "";
  const pct = o.pct == null ? "" : `<span class="status-label-pct">${Math.round(o.pct)}%</span>`;
  const style = o.style ? ` style="${escapeHtml(o.style)}"` : "";
  return `<span class="status-label${tone}${extra}"${title}${style}>${o.lead || ""}<span class="status-label-text">${escapeHtml(o.text)}</span>${pct}</span>`;
}

/** Значок «исправлено» после названия: карандаш с подсказкой «Исправлено. Было: …». */
export function fixedMarkHtml(title) {
  return `<span class="fixed-mark" role="img" aria-label="${escapeHtml(t("lib.fixedBadge"))}" title="${escapeHtml(title)}">${icon("pencil", "sm")}</span>`;
}

/** Метка книги в очереди слева направо: статус обработки → кольцо/иконка + текст. */
export function queueStatusHtml(it, pendingOverride = null) {
  const pct = Math.max(0, Math.min(100, Math.round(Number(it.checkpoint_pct || 0))));
  const rev = it.status === "done"
    ? (pendingOverride != null ? Number(pendingOverride) : Number(it.pending_review_count || 0))
    : 0;
  if (it.status === "running") {
    const live = Math.max(0, Math.min(100, Math.round(Number(it.item_pct ?? it.progress_pct ?? 0))));
    if (state.rateLimitIds && state.rateLimitIds.has(it.id)) {
      // Лимит провайдера (HTTP 429): процент «застыл» — показываем понятный статус вместо бегущего кольца.
      return statusLabelHtml({ tone: "warn", cls: "is-paused", lead: progressRing(live, { size: "sm", paused: true }), text: t("status.paused"), pct: live > 0 ? live : null, title: t("status.pausedTitle") });
    }
    return live > 0
      ? statusLabelHtml({ cls: "is-running", lead: progressRing(live, { size: "sm" }), text: t("status.running"), pct: live })
      : statusLabelHtml({ cls: "is-running", lead: progressRing(0, { size: "sm" }), text: t("status.working") });
  }
  if (it.status === "stopped") {
    return statusLabelHtml({ tone: "warn", lead: progressRing(pct, { size: "sm", paused: true }), text: t("status.stopped"), pct: pct > 0 ? pct : null });
  }
  if (it.status === "done") {
    if (rev > 0) return statusLabelHtml({ tone: "review", lead: icon("eye", "sm"), text: t("status.reviewCount", { count: rev }) });
    const aiShort = isAiRetryable(it) ? aiOutcomeShort(itemAiOutcome(it)) : "";
    if (aiShort) {
      return statusLabelHtml({ tone: "warn", lead: icon("alert", "sm"), text: aiShort, title: aiOutcomeTitle(itemAiOutcome(it), Boolean(it.used_ai)) });
    }
    if (!it.finalized || it.unsaved) {
      return statusLabelHtml({ tone: "warn", lead: icon("pencil", "sm"),
        text: t(it.finalized ? "lib.statusUnsaved" : "lib.statusDraft"),
        title: t(it.finalized ? "lib.statusUnsavedTitle" : "lib.statusDraftTitle") });
    }
    return statusLabelHtml({ tone: "ok", lead: icon("check", "sm"), text: t("lib.statusDone") });
  }
  if (it.status === "error") {
    return statusLabelHtml({ tone: "err", lead: icon("alert", "sm"), text: t("status.error") });
  }
  if (it.has_checkpoint) {
    return statusLabelHtml({ tone: "warn", lead: progressRing(pct, { size: "sm", paused: true }), text: t("status.canResume"), pct: pct > 0 ? pct : null });
  }
  return statusLabelHtml({ text: t("status.pending") });
}

/** Живое обновление процента у карточки в очереди (без перерисовки списка). */
export function updateQueueRunningPct(pct, itemId = "") {
  const p = Math.max(0, Math.min(100, Math.round(Number(pct) || 0)));
  if (p <= 0) return;
  const qi = itemId ? (state.queue || []).find((x) => x && x.id === itemId) : null;
  if (qi) qi.item_pct = Math.max(Math.round(Number(qi.item_pct || 0)), p);
  let el = null;
  if (itemId) {
    const cards = document.querySelectorAll("#queue-list .q-card");
    for (const c of cards) {
      if (c.dataset.id === itemId) {
        el = c.querySelector(".status-label.is-running");
        if (!el) return; // карточка есть, но книга на паузе по лимиту/уже не идёт — чужую метку не трогаем
        break;
      }
    }
  }
  if (!el) el = document.querySelector("#queue-list .status-label.is-running");
  if (!el) return;
  const text = el.querySelector(".status-label-text");
  if (text) text.textContent = t("status.running");
  let pctEl = el.querySelector(".status-label-pct");
  if (!pctEl) {
    pctEl = document.createElement("span");
    pctEl.className = "status-label-pct";
    el.appendChild(pctEl);
  }
  pctEl.textContent = `${p}%`;
  setRingProgress(el, p);
}
