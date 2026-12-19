/* Модуль runpopover.js — плашка «В работе N%» в шапке и поповер со списком книг запуска.
   Общий процент запуска показываем только здесь, на кнопке «Обработка · N%» и в итоговой строке поповера;
   у книги в списке и в центральной карточке — процент именно этой книги. */
"use strict";

import { $, state } from "./state.js";
import { t } from "./i18n.js";
import { escapeHtml, formatEtaRu } from "./utils.js";
import { progressRing, setRingProgress } from "./icons.js";
import { estimateRunEta, monotonicPct, runSummary } from "./queueprogress.js";

let popEl = null;

export function runElapsedSec() {
  return state.runStartedAtMs > 0 ? Math.max(0, Math.floor((Date.now() - state.runStartedAtMs) / 1000)) : 0;
}

/** Сводка текущего запуска; общий процент не идёт назад. */
export function currentRunSummary() {
  const sum = runSummary(state.queue, { pausedIds: state.rateLimitIds, serverPct: state.runPctServer });
  state.runPct = monotonicPct(state.runPct || 0, sum.pct);
  sum.pct = state.runPct;
  return sum;
}

export function currentRunPct() {
  return state.running ? currentRunSummary().pct : 0;
}

/** Оценка остатка: серверная (с поправкой на прошедшее время) или по скорости; на паузе по лимиту — своя подпись. */
export function currentRunEta(summary = null) {
  const sum = summary || currentRunSummary();
  let serverEtaSec = null;
  if (state.etaAnchorSec != null) {
    serverEtaSec = state.etaAnchorSec - Math.floor((Date.now() - state.etaAnchorMs) / 1000);
    if (serverEtaSec < 5) serverEtaSec = null;
  }
  return estimateRunEta({ elapsedSec: runElapsedSec(), runPct: sum.pct, serverEtaSec, paused: sum.paused });
}

function etaValueText(eta) {
  return eta.kind === "value" ? formatEtaRu(eta.sec) : "";
}

function pillEl() {
  return $("btn-return-processing");
}

export function renderRunPill() {
  const btn = pillEl();
  if (!btn) return;
  const sum = state.running ? currentRunSummary() : null;
  const show = Boolean(sum && sum.total > 0);
  btn.classList.toggle("hidden", !show);
  if (!show) {
    closeRunPopover();
    return;
  }
  let ring = btn.querySelector(".ring");
  if (!ring) {
    btn.innerHTML = `${progressRing(sum.pct)}<span class="btn-running-label"></span><span class="btn-running-pct"></span>`;
    ring = btn.querySelector(".ring");
  }
  setRingProgress(ring, sum.pct);
  btn.classList.toggle("is-paused", sum.paused);
  const label = btn.querySelector(".btn-running-label");
  if (label) label.textContent = sum.paused ? t("status.paused") : t("nav.running");
  const pctEl = btn.querySelector(".btn-running-pct");
  if (pctEl) pctEl.textContent = `${sum.pct}%`;
  btn.title = t("nav.runningTitle");
  btn.setAttribute("aria-haspopup", "dialog");
  btn.setAttribute("aria-expanded", String(Boolean(popEl)));
  if (popEl) fillRunPopover(sum);
}

function bookTitle(it) {
  return it.book_title || it.name || "";
}

function summaryLine(sum) {
  if (sum.paused) return t("runpop.summaryPaused", { done: sum.done, total: sum.total, pct: sum.pct });
  const eta = currentRunEta(sum);
  if (eta.kind === "value" && eta.sec > 0) {
    return t("runpop.summary", { done: sum.done, total: sum.total, pct: sum.pct, eta: etaValueText(eta) });
  }
  return t("runpop.summaryNoEta", { done: sum.done, total: sum.total, pct: sum.pct });
}

function rowHtml(row, it) {
  const phaseLabel = t(`runpop.phase.${row.phase}`);
  const stage = row.phase === "running" || row.phase === "paused"
    ? (state.itemStageById && state.itemStageById[row.id]) || t("runpop.stagePrep")
    : "";
  const sub = stage ? `${stage} · ${phaseLabel}` : phaseLabel;
  const showPct = row.phase !== "queued" && !(row.phase === "error" && row.pct === 0);
  return `<button class="run-pop-row is-${row.phase}" type="button" data-run-pop-id="${escapeHtml(row.id)}" title="${escapeHtml(t("runpop.openBook"))}">`
    + `<span class="run-pop-name">${escapeHtml(bookTitle(it))}</span>`
    + `<span class="run-pop-pct tabular">${showPct ? `${row.pct}%` : ""}</span>`
    + `<span class="run-pop-sub">${escapeHtml(sub)}</span>`
    + `<span class="run-pop-bar" aria-hidden="true"><i style="width:${showPct ? row.pct : 0}%"></i></span>`
    + `</button>`;
}

function fillRunPopover(sum) {
  if (!popEl) return;
  const byId = new Map((state.queue || []).map((x) => [x.id, x]));
  const list = popEl.querySelector(".run-pop-list");
  const prevScroll = list ? list.scrollTop : 0;
  const rows = sum.rows.filter((r) => byId.has(r.id));
  const body = rows.length
    ? rows.map((r) => rowHtml(r, byId.get(r.id))).join("")
    : `<div class="run-pop-empty">${escapeHtml(t("runpop.empty"))}</div>`;
  popEl.innerHTML = `<div class="run-pop-head">${escapeHtml(t("runpop.title"))}</div>`
    + `<div class="run-pop-list">${body}</div>`
    + `<div class="run-pop-foot"><span class="run-pop-summary tabular">${escapeHtml(summaryLine(sum))}</span>`
    + `<span class="run-pop-bar is-total" aria-hidden="true"><i style="width:${sum.pct}%"></i></span></div>`;
  const nl = popEl.querySelector(".run-pop-list");
  if (nl) nl.scrollTop = prevScroll;
}

function placePopover() {
  const btn = pillEl();
  if (!popEl || !btn) return;
  const a = btn.getBoundingClientRect();
  const w = popEl.getBoundingClientRect().width;
  popEl.style.left = `${Math.max(8, Math.min(a.left, window.innerWidth - w - 8))}px`;
  popEl.style.top = `${a.bottom + 6}px`;
}

function onOutside(ev) {
  const btn = pillEl();
  if (popEl && !popEl.contains(ev.target) && !(btn && btn.contains(ev.target))) closeRunPopover();
}

function onKey(ev) {
  if (ev.key === "Escape" && popEl) {
    ev.stopPropagation();
    closeRunPopover(true);
  }
}

function openBook(id) {
  closeRunPopover();
  const cards = document.querySelectorAll("#queue-list .q-card");
  for (const card of cards) {
    if (card.dataset.id === id) {
      if (typeof card.scrollIntoView === "function") card.scrollIntoView({ block: "nearest" });
      card.click();
      return;
    }
  }
  // Карточки нет: книга в свёрнутой группе — раскрываем и повторяем.
  document.dispatchEvent(new CustomEvent("queue-reveal", { detail: { id } }));
  for (const card of document.querySelectorAll("#queue-list .q-card")) {
    if (card.dataset.id === id) { card.click(); return; }
  }
}

export function closeRunPopover(restoreFocus = false) {
  if (!popEl) return;
  document.removeEventListener("mousedown", onOutside, true);
  document.removeEventListener("keydown", onKey, true);
  window.removeEventListener("resize", placePopover);
  popEl.remove();
  popEl = null;
  state.runPopoverOpen = false;
  const btn = pillEl();
  if (btn) {
    btn.setAttribute("aria-expanded", "false");
    if (restoreFocus) btn.focus({ preventScroll: true });
  }
}

export function toggleRunPopover() {
  if (popEl) {
    closeRunPopover();
    return;
  }
  const sum = state.running ? currentRunSummary() : null;
  if (!sum || !sum.total) return;
  popEl = document.createElement("div");
  popEl.className = "run-pop";
  popEl.setAttribute("role", "dialog");
  popEl.setAttribute("aria-label", t("runpop.aria"));
  popEl.addEventListener("click", (ev) => {
    const row = ev.target.closest("[data-run-pop-id]");
    if (row) openBook(row.getAttribute("data-run-pop-id"));
  });
  document.body.appendChild(popEl);
  fillRunPopover(sum);
  placePopover();
  state.runPopoverOpen = true;
  requestAnimationFrame(() => popEl && popEl.classList.add("is-open"));
  const btn = pillEl();
  if (btn) btn.setAttribute("aria-expanded", "true");
  document.addEventListener("mousedown", onOutside, true);
  document.addEventListener("keydown", onKey, true);
  window.addEventListener("resize", placePopover);
}
