/* Модуль batchreview.js — «Принять уверенные и сохранить»: пакетное действие над книгами очереди.
   Окно со сводкой до запуска (сколько уверенных правок, сколько книг готово, у каких остались спорные
   правки или сбой ИИ), запуск и итог по каждой книге. Спорные правки никогда не принимаются молча.
   Сервер: /api/queue/batch-review/{plan,run}. */
"use strict";

import { $, state } from "./state.js";
import { api } from "./api.js";
import { escapeHtml } from "./utils.js";
import { t } from "./i18n.js";

let hooks = { toast: () => {}, beforeRun: async () => true, onResult: () => {} };
let busy = false;

/** Книги для действия: в режиме «Выбрать» — отмеченные, иначе вся очередь (null). */
function targetIds() {
  if (!state.queueSelectMode) return null;
  return (state.queue || []).filter((q) => q && state.checkedQueueIds.has(q.id)).map((q) => q.id);
}

function reasonLabel(code) {
  const key = `bres.reason.${code}`;
  const text = t(key);
  return text === key ? code : text;
}

function closeModal(el) {
  el.classList.add("hidden");
  setTimeout(() => el.remove(), 200);
}

function buildModal() {
  const el = document.createElement("div");
  el.className = "modal-backdrop";
  el.setAttribute("role", "dialog");
  el.setAttribute("aria-modal", "true");
  el.innerHTML = `<div class="modal-card modal-sm bres-card">
    <div class="modal-head"><h3 data-bres-title></h3></div>
    <div class="modal-body" data-bres-body></div>
    <div class="modal-foot"><div class="modal-foot-right" data-bres-foot></div></div>
  </div>`;
  document.body.appendChild(el);
  return el;
}

function setFoot(el, buttons) {
  const foot = el.querySelector("[data-bres-foot]");
  foot.innerHTML = buttons
    .map((b) => `<button type="button" class="btn ${b.primary ? "btn-primary" : "btn-secondary"} btn-sm" data-bres-act="${b.act}"${b.disabled ? " disabled" : ""}>${escapeHtml(b.label)}</button>`)
    .join("");
}

function summaryHtml(plan, scopeAll) {
  const lines = [
    t("bres.planBooks", { n: plan.actionable, total: plan.total }),
    t("bres.planConfident", { n: plan.confident }),
    t("bres.planReady", { n: plan.ready }),
  ];
  if (plan.needs_review) lines.push(t("bres.planReview", { n: plan.needs_review }));
  let html = `<ul class="bres-list">${lines.map((l) => `<li>${escapeHtml(l)}</li>`).join("")}</ul>`;
  html += `<p class="muted bres-note">${escapeHtml(t("bres.planNote"))}</p>`;
  if (plan.risky) {
    html += `<label class="bres-risky"><input type="checkbox" data-bres-risky> <span>${escapeHtml(t("bres.riskyConfirm", { n: plan.risky }))}</span></label>`;
  }
  if (!scopeAll) html += `<p class="muted bres-note">${escapeHtml(t("bres.scopeSelected"))}</p>`;
  return html;
}

function resultHtml(res) {
  const head = [
    t("bres.resAccepted", { n: res.accepted || 0 }),
    t("bres.resSaved", { n: res.saved || 0 }),
  ];
  const conflicts = (res.books || []).filter(b => b.native_skipped_count > 0);
  if (conflicts.length) head.push(t("rev.nativeSummary") + " " + conflicts.map(b => b.title).join(", "));
  if (res.needs_review) head.push(t("bres.resReview", { n: res.needs_review }));
  if (res.needs_confirm) head.push(t("bres.resConfirm", { n: res.needs_confirm }));
  if (res.failed) head.push(t("bres.resFailed", { n: res.failed }));
  let html = `<ul class="bres-list">${head.map((l) => `<li>${escapeHtml(l)}</li>`).join("")}</ul>`;
  if (res.no_space) html += `<p class="bres-warn">${escapeHtml(res.no_space.message || reasonLabel("no_space"))}</p>`;
  const skipped = (res.books || []).filter((b) => !b.ok);
  if (skipped.length) {
    html += `<p class="muted bres-note">${escapeHtml(t("bres.resSkippedTitle"))}</p><ul class="bres-list bres-skipped">`
      + skipped.map((b) => {
        const why = b.code === "pending_review"
          ? t("bres.reason.pending_review", { n: b.remaining_review || 0 })
          : reasonLabel(b.reason || b.code);
        return `<li><b>${escapeHtml(b.title || "")}</b> — ${escapeHtml(why)}</li>`;
      }).join("")
      + "</ul>";
  }
  return html;
}

async function run(modal, ids, save, riskyChecked, plan) {
  if (busy) return;
  busy = true;
  const body = modal.querySelector("[data-bres-body]");
  setFoot(modal, [{ act: "close", label: t("bres.close"), disabled: true }]);
  body.innerHTML = `<p>${escapeHtml(t("bres.running"))}</p>`;
  try {
    if (!(await hooks.beforeRun())) {
      closeModal(modal);
      return;
    }
    const riskyIds = riskyChecked ? (plan.books || []).filter((b) => b.risk).map((b) => b.item_id) : [];
    const res = await api().batch_review_run(ids, save, riskyIds);
    if (!res || !res.ok) {
      body.innerHTML = `<p class="bres-warn">${escapeHtml((res && res.message) || t("rev.saveShortFail"))}</p>`;
      return;
    }
    body.innerHTML = resultHtml(res);
    hooks.onResult(res);
  } catch (_e) {
    body.innerHTML = `<p class="bres-warn">${escapeHtml(t("rev.saveShortFail"))}</p>`;
  } finally {
    busy = false;
    setFoot(modal, [{ act: "close", label: t("bres.close"), primary: true }]);
    const btn = modal.querySelector("[data-bres-act=close]");
    if (btn) btn.focus({ preventScroll: true });
  }
}

export async function openBatchReview() {
  if (busy || !api() || !api().batch_review_plan) return;
  const ids = targetIds();
  if (ids && !ids.length) {
    hooks.toast(t("bres.pickBooks"), "info");
    return;
  }
  const plan = await api().batch_review_plan(ids);
  if (!plan || !plan.ok) {
    hooks.toast((plan && plan.message) || t("rev.saveShortFail"), "warn");
    return;
  }
  const modal = buildModal();
  modal.querySelector("[data-bres-title]").textContent = t("bres.title");
  const body = modal.querySelector("[data-bres-body]");
  const onKey = (ev) => { if (ev.key === "Escape" && !busy) { closeModal(modal); document.removeEventListener("keydown", onKey, true); } };
  document.addEventListener("keydown", onKey, true);
  if (!plan.actionable) {
    body.innerHTML = `<p>${escapeHtml(t("bres.nothing"))}</p>`;
    setFoot(modal, [{ act: "close", label: t("bres.close"), primary: true }]);
  } else {
    body.innerHTML = summaryHtml(plan, ids === null);
    setFoot(modal, [
      { act: "close", label: t("bres.cancel") },
      { act: "accept", label: t("bres.acceptOnly") },
      { act: "save", label: t("bres.acceptSave"), primary: true },
    ]);
  }
  modal.addEventListener("click", (ev) => {
    if (ev.target === modal && !busy) { closeModal(modal); return; }
    const btn = ev.target.closest("[data-bres-act]");
    if (!btn || btn.disabled) return;
    const act = btn.dataset.bresAct;
    if (act === "close") {
      closeModal(modal);
      document.removeEventListener("keydown", onKey, true);
      return;
    }
    const risky = modal.querySelector("[data-bres-risky]");
    run(modal, ids, act === "save", Boolean(risky && risky.checked), plan);
  });
}

export function initBatchReview(h) {
  hooks = { ...hooks, ...h };
  const btn = $("btn-batch-review");
  if (btn) btn.addEventListener("click", () => { openBatchReview(); });
}
