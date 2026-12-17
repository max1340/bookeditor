/* Модуль authors.js — окно «Авторы»: один автор под разными именами («Николай Грошев» / «Грошев Н.Г.»).
   Сервер находит похожие имена и хранит подтверждённые слияния; здесь только показ и кнопки.
   Файлы книг не меняются: объединяется показ на полке. */
"use strict";

import { $, state } from "./state.js";
import { api } from "./api.js";
import { icon } from "./icons.js";
import { escapeHtml, isPlaceholderAuthor } from "./utils.js";
import { t, tp } from "./i18n.js";

const view = {
  data: null,
  ai: null,
  poll: null,
  busy: false,
  wizardStep2: false,
  hooks: { toast: () => {}, onLibrary: () => {} },
};

function booksText(n) {
  return tp("plural.books", n);
}

function booksForAuthor(authorName) {
  const target = String(authorName || "").trim();
  if (!target) return [];
  const out = [];
  for (const e of state.library || []) {
    const g = String((e && (e.author_group || e.author_display || e.author)) || "").trim();
    if (g === target) {
      out.push(String((e && e.title) || t("lib.untitled")).trim());
    }
  }
  return out;
}

function previewText(sourceName, intoName = "") {
  const titles = booksForAuthor(sourceName);
  if (!titles.length) return "";
  const shown = titles.slice(0, 3).map((x) => `«${x}»`).join(", ");
  const rest = titles.length > 3 ? t("auth.andMore", { count: titles.length - 3 }) : "";
  const verb = titles.length === 1 ? t("auth.moveOne") : t("auth.moveMany");
  void intoName; // куда — видно по выбранному автору, в подсказке не повторяем
  return `${verb} ${booksText(titles.length)}: ${shown}${rest}`;
}

function suggestionRow(s) {
  const why = s.reason ? `<p class="authors-why">${escapeHtml(s.reason)}</p>` : "";
  const prev = previewText(s.source);
  const prevHtml = prev ? `<p class="authors-preview">${escapeHtml(prev)}</p>` : "";
  return `<div class="authors-row" data-source="${escapeHtml(s.source)}" data-into="${escapeHtml(s.into)}">
    <div class="authors-main">
      <div class="authors-pair">
        <span class="authors-name">${escapeHtml(s.source)}<small>${escapeHtml(booksText(s.source_count))}</small></span>
        <span class="authors-arrow" aria-hidden="true">→</span>
        <span class="authors-name">${escapeHtml(s.into)}<small>${escapeHtml(booksText(s.into_count))}</small></span>
      </div>${why}${prevHtml}
    </div>
    <div class="authors-actions">
      <button class="btn btn-primary btn-sm" type="button" data-authors-act="merge">${escapeHtml(t("auth.mergeBtn"))}</button>
      <button class="btn btn-ghost btn-sm" type="button" data-authors-act="dismiss" title="${escapeHtml(t("auth.dismissTitle"))}">${escapeHtml(t("auth.dismissBtn"))}</button>
    </div>
  </div>`;
}

function mergedRow(m) {
  return `<div class="authors-row" data-name="${escapeHtml(m.from)}">
    <div class="authors-pair">
      <span class="authors-name">${escapeHtml(m.from)}</span>
      <span class="authors-arrow" aria-hidden="true">→</span>
      <span class="authors-name">${escapeHtml(m.to)}</span>
    </div>
    <div class="authors-actions">
      <button class="btn btn-ghost btn-sm" type="button" data-authors-act="unmerge" title="${escapeHtml(t("auth.unmergeTitle"))}">${escapeHtml(t("auth.unmergeBtn"))}</button>
    </div>
  </div>`;
}

function optionsHtml(authors) {
  return authors.map((a) => `<option value="${escapeHtml(a.name)}">${escapeHtml(a.name)} · ${escapeHtml(booksText(a.count))}</option>`).join("");
}

function aiSection(d) {
  const ai = view.ai || {};
  const found = Array.isArray(ai.suggestions) ? ai.suggestions : [];
  const model = ai.model || (state.settings && state.settings.model) || "";
  const canRun = d.authors.length >= 2;
  let head;
  if (ai.running) {
    head = `<div class="authors-ai-head">
      <div class="authors-ai-text">
        <span class="authors-ai-title">${escapeHtml(t("auth.aiTitle"))}</span>
        <span class="authors-ai-desc">${escapeHtml(t("auth.aiRunning", { done: ai.done || 0, total: ai.total || 1 }))}</span>
      </div>
    </div>`;
  } else {
    const note = t("auth.aiDesc", { model: model ? ` · ${model}` : "" });
    head = `<div class="authors-ai-head">
      <div class="authors-ai-text">
        <span class="authors-ai-title">${escapeHtml(t("auth.aiTitle"))}</span>
        <span class="authors-ai-desc" title="${escapeHtml(t("auth.aiDescTitle"))}">${escapeHtml(note)}</span>
      </div>
      <button id="btn-authors-ai" class="btn btn-secondary btn-sm" type="button"${canRun ? "" : " disabled"}>${escapeHtml(ai.checked ? t("auth.aiAgain") : t("auth.aiCheck"))}</button>
    </div>`;
  }
  let result = "";
  if (ai.error) {
    result = `<p class="authors-empty authors-error">${escapeHtml(ai.error)}</p>`;
  } else if (found.length) {
    result = found.map(suggestionRow).join("");
  } else if (ai.checked && !ai.running) {
    result = `<p class="authors-empty">${escapeHtml(t("auth.aiNoNew"))}</p>`;
  }
  return `<section class="authors-sec authors-ai">${head}${result}</section>`;
}

function updateManualPreview() {
  const body = $("authors-body");
  if (!body) return;
  const el = body.querySelector("[data-authors-manual-preview]");
  const srcEl = body.querySelector("[data-authors-src]");
  const dstEl = body.querySelector("[data-authors-dst]");
  if (!el || !srcEl || !dstEl) return;
  if (srcEl.value === dstEl.value) {
    el.textContent = t("auth.pickTwo");
    el.classList.add("is-muted");
    return;
  }
  const msg = previewText(srcEl.value, dstEl.value);
  el.textContent = msg;
  el.classList.toggle("is-muted", !msg);
}

function render() {
  const body = $("authors-body");
  if (!body) return;
  const d = view.data || { authors: [], suggestions: [], merged: [] };
  const n = d.suggestions.length + ((view.ai && view.ai.suggestions) || []).length;
  const baseSub = n
    ? t("auth.subSuggest", { count: n })
    : t("auth.subShelf", { authors: tp("plural.authors", d.authors.length) });
  const sub = $("lib-order-subtitle");
  const panel = $("panel-order-authors");
  const authorsActive = !panel || !panel.classList.contains("hidden");
  if (sub && authorsActive) {
    sub.textContent = view.wizardStep2 ? t("auth.step2", { sub: baseSub }) : baseSub;
  }

  const parts = [];
  if (n) {
    parts.push(`<section class="authors-sec"><h3 class="authors-h">${escapeHtml(t("auth.suggestSec"))}</h3>${d.suggestions.map(suggestionRow).join("")}</section>`);
  } else {
    parts.push(`<section class="authors-sec"><p class="authors-empty" title="${escapeHtml(t("auth.noSuggestTitle"))}">${escapeHtml(t("auth.noSuggest"))}</p></section>`);
  }
  parts.push(aiSection(d));
  if (d.authors.length >= 2) {
    parts.push(`<section class="authors-sec"><h3 class="authors-h">${escapeHtml(t("auth.manualSec"))}</h3>
      <div class="authors-manual">
        <label class="authors-field"><span>${escapeHtml(t("auth.whoLabel"))}</span><select data-authors-src class="input">${optionsHtml(d.authors)}</select></label>
        <button type="button" class="btn-icon authors-swap-btn" data-authors-swap title="${escapeHtml(t("auth.swapTitle"))}" aria-label="${escapeHtml(t("auth.swapTitle"))}">${icon("swap", "sm")}</button>
        <label class="authors-field"><span>${escapeHtml(t("auth.intoLabel"))}</span><select data-authors-dst class="input">${optionsHtml(d.authors)}</select></label>
        <button id="btn-authors-manual" class="btn btn-secondary btn-sm" type="button">${escapeHtml(t("auth.mergeBtn"))}</button>
      </div>
      <p class="authors-preview authors-manual-preview" data-authors-manual-preview></p>
    </section>`);
  }
  if (d.merged.length) {
    parts.push(`<details class="authors-sec authors-merged-details">
      <summary class="authors-h authors-merged-summary"><span>${escapeHtml(t("auth.mergedGroup", { count: d.merged.length }))}</span>${icon("chevron-down", "xs")}</summary>
      <div class="authors-merged-list">${d.merged.map(mergedRow).join("")}</div>
    </details>`);
  }
  body.innerHTML = parts.join("");
  const dst = body.querySelector("[data-authors-dst]");
  if (dst && dst.options.length > 1) dst.selectedIndex = 1;
  updateManualPreview();
}

function stopPoll() {
  if (view.poll) clearTimeout(view.poll);
  view.poll = null;
}

// Пока модель думает, раз в пару секунд спрашиваем сервер о ходе проверки.
function schedulePoll() {
  stopPoll();
  if (!(view.ai && view.ai.running) || !isAuthorsOpen()) return;
  view.poll = setTimeout(async () => {
    view.poll = null;
    const res = await api().get_author_overview();
    applyReply(res);
  }, 1500);
}

function applyReply(res) {
  if (!res || !res.ok) return false;
  if (res.authors) view.data = res.authors;
  const wasRunning = Boolean(view.ai && view.ai.running);
  view.ai = res.author_ai || null;
  if (wasRunning && view.ai && !view.ai.running) {
    const n = (view.ai.suggestions || []).length;
    if (view.ai.error) view.hooks.toast(t("auth.aiFailToast"), "warn");
    else view.hooks.toast(n ? t("auth.aiFoundToast", { count: n }) : t("auth.aiNoneToast"), "ok");
  }
  state.authorSuggestions = Number(res.author_suggestions || 0);
  if (Array.isArray(res.library)) view.hooks.onLibrary(res.library);
  render();
  schedulePoll();
  return true;
}

export function isAuthorsOpen() {
  const m = $("modal-lib-order");
  const p = $("panel-order-authors");
  return Boolean(m && !m.classList.contains("hidden") && (!p || !p.classList.contains("hidden")));
}

export async function loadAuthorsTab(opts = {}) {
  if (!api() || !api().get_author_overview) return;
  view.wizardStep2 = Boolean(opts && opts.wizardStep2);
  view.data = null;
  render();
  const res = await api().get_author_overview();
  if (!applyReply(res)) view.hooks.toast(t("auth.loadFailToast"), "warn");
}

export async function openAuthorsModal(opts = {}) {
  if (view.hooks.onOpenTab) {
    view.hooks.onOpenTab("authors", opts);
    return;
  }
  const m = $("modal-lib-order");
  if (m) m.classList.remove("hidden");
  await loadAuthorsTab(opts);
}

export function rerenderAuthorsIfOpen() {
  if (isAuthorsOpen()) render();
}

export function stopAuthorsPoll() {
  view.wizardStep2 = false;
  stopPoll();
}

export function closeAuthorsModal() {
  const m = $("modal-lib-order");
  if (m) m.classList.add("hidden");
  stopAuthorsPoll();
}

async function run(call, okText) {
  if (view.busy) return;
  view.busy = true;
  try {
    const res = await call();
    if (applyReply(res)) {
      if (okText) view.hooks.toast(okText, "ok");
      const skipped = Array.isArray(res.skipped_processing) ? res.skipped_processing.length : 0;
      if (skipped > 0) {
        view.hooks.toast(t("auth.skippedProcessingToast", { count: skipped }), "warn");
      }
    } else {
      view.hooks.toast((res && res.message) || t("auth.actionFailToast"), "warn");
    }
  } finally {
    view.busy = false;
  }
}

export function initAuthorsUi(hooks) {
  view.hooks = { ...view.hooks, ...(hooks || {}) };
  const body = $("authors-body");
  if (!body) return;
  body.addEventListener("change", (e) => {
    if (e.target.closest("[data-authors-src]") || e.target.closest("[data-authors-dst]")) {
      updateManualPreview();
    }
  });
  body.addEventListener("click", (e) => {
    if (e.target.closest("[data-authors-swap]")) {
      const srcEl = body.querySelector("[data-authors-src]");
      const dstEl = body.querySelector("[data-authors-dst]");
      if (srcEl && dstEl) {
        const tmp = srcEl.value;
        srcEl.value = dstEl.value;
        dstEl.value = tmp;
        updateManualPreview();
      }
      return;
    }
    const manual = e.target.closest("#btn-authors-manual");
    if (manual) {
      const src = body.querySelector("[data-authors-src]").value;
      const dst = body.querySelector("[data-authors-dst]").value;
      if (src === dst) {
        view.hooks.toast(t("auth.pickTwo"), "warn");
        return;
      }
      run(() => api().merge_authors([src], dst), t("auth.mergedOkToast"));
      return;
    }
    if (e.target.closest("#btn-authors-ai")) {
      run(() => api().start_author_ai_check());
      return;
    }
    const btn = e.target.closest("[data-authors-act]");
    if (!btn) return;
    const row = btn.closest(".authors-row");
    const act = btn.dataset.authorsAct;
    if (act === "merge") {
      run(() => api().merge_authors([row.dataset.source], row.dataset.into), t("auth.mergedOkToast"));
    } else if (act === "dismiss") {
      run(() => api().dismiss_author_suggestion(row.dataset.source, row.dataset.into), t("auth.dismissedToast"));
    } else if (act === "unmerge") {
      run(() => api().unmerge_author(row.dataset.name), t("auth.unmergedToast"));
    }
  });
}

// Кнопка «Порядок в библиотеке» и счётчики на вкладках.
export function syncAuthorsButton(items) {
  const names = new Set();
  for (const e of items || []) {
    const g = String((e && (e.author_group || e.author_display)) || "");
    if (g && !isPlaceholderAuthor(g)) names.add(g);
  }
  const dupN = Number(state.authorSuggestions || 0);
  const authBadge = $("tab-order-authors-count");
  if (authBadge) {
    authBadge.textContent = String(dupN);
    authBadge.classList.toggle("hidden", dupN === 0);
  }
  const authTab = $("tab-order-authors");
  if (authTab) authTab.disabled = names.size < 2 && dupN === 0;
}
