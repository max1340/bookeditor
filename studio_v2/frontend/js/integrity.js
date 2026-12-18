/* Модуль integrity.js — фоновая проверка целостности библиотеки (только чтение).
   Запуск только по нажатию кнопки пользователем; переключение вкладок лишь
   загружает текущий снимок без запуска проверки. */
"use strict";

import { $ } from "./state.js";
import { api } from "./api.js";
import { escapeHtml } from "./utils.js";
import { t, tp } from "./i18n.js";

const POLL_MS = 400;

const view = {
  report: null,
  filter: "issues",
  timer: 0,
  starting: false,
  confirm: "",
  busy: false,
  hooks: { toast: () => {} },
};

export function isIntegrityOpen() {
  const m = $("modal-lib-order");
  const p = $("panel-order-integrity");
  return Boolean(m && !m.classList.contains("hidden") && p && !p.classList.contains("hidden"));
}

export function stopIntegrityPoll() {
  if (view.timer) {
    clearTimeout(view.timer);
    view.timer = 0;
  }
}

function schedulePoll() {
  stopIntegrityPoll();
  if (!isIntegrityOpen() || !view.report || !view.report.running) return;
  view.timer = setTimeout(pollOnce, POLL_MS);
}

async function pollOnce() {
  view.timer = 0;
  if (!isIntegrityOpen() || !api() || !api().get_integrity_check) return;
  const res = await api().get_integrity_check();
  if (!isIntegrityOpen()) return;
  if (res && res.ok) {
    view.report = res;
    render();
    if (res.running) schedulePoll();
  }
}

function statusBadge(status) {
  const key = {
    ok: "integrity.statusOk",
    warning: "integrity.statusWarn",
    error: "integrity.statusErr",
    unavailable: "integrity.statusUnavail",
  }[status] || "integrity.statusOk";
  const cls = {
    ok: "is-ok",
    warning: "is-warn",
    error: "is-err",
    unavailable: "is-unavail",
  }[status] || "is-ok";
  return `<span class="integrity-badge ${cls}">${escapeHtml(t(key))}</span>`;
}

function issueListHtml(issues) {
  if (!Array.isArray(issues) || !issues.length) return "";
  return `<ul class="integrity-issues">${issues.map((iss) => {
    const pathLine = iss.path ? `<span class="integrity-path">${escapeHtml(iss.path)}</span>` : "";
    return `<li class="integrity-issue is-${escapeHtml(iss.severity || "warning")}">`
      + `<span>${escapeHtml(iss.message || iss.code || "")}</span>${pathLine}</li>`;
  }).join("")}</ul>`;
}

const CLEAN_CODES = new Set(["orphan_work", "orphan_session", "orphan_baseline", "orphan_library_file", "temp_leftover"]);
const REVEAL_CODES = new Set(["orphan_library_file"]);
const GROUP_MIN = 4;
const GROUP_OPEN_MAX = 6;

// Однотипные находки (например, десятки рабочих копий без записи в индексе) сворачиваются в одну группу:
// сообщение показывается один раз, ниже — только имена файлов, полный путь лежит в подсказке.
function groupedIssuesHtml(issues) {
  if (!Array.isArray(issues) || !issues.length) return "";
  const groups = new Map();
  for (const iss of issues) {
    const key = `${iss.severity || "warning"}|${iss.code || ""}|${iss.message || ""}`;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(iss);
  }
  const single = [];
  const html = [];
  for (const list of groups.values()) {
    if (list.length < GROUP_MIN || !list.every((iss) => iss.path)) {
      single.push(...list);
      continue;
    }
    const head = list[0];
    const canClean = CLEAN_CODES.has(head.code);
    const canReveal = REVEAL_CODES.has(head.code);
    const items = list.map((iss) => {
      const name = String(iss.path).split(/[\\/]/).filter(Boolean).pop() || iss.path;
      const reveal = canReveal
        ? `<button type="button" class="integrity-link" data-integrity-reveal="${escapeHtml(iss.path)}">${escapeHtml(t("integrity.reveal"))}</button>`
        : "";
      return `<li title="${escapeHtml(iss.path)}"><span class="integrity-file-name">${escapeHtml(name)}</span>${reveal}</li>`;
    }).join("");
    const code = escapeHtml(head.code);
    let actions = "";
    if (canClean) {
      actions = view.confirm === head.code
        ? `<div class="integrity-group-actions"><span class="integrity-confirm-text">${escapeHtml(t("integrity.cleanConfirm", { count: list.length }))}</span>`
          + `<button type="button" class="btn btn-sm" data-integrity-clean-yes="${code}"${view.busy ? " disabled" : ""}>${escapeHtml(t("integrity.cleanYes"))}</button>`
          + `<button type="button" class="btn btn-ghost btn-sm" data-integrity-clean-no="1">${escapeHtml(t("integrity.cleanNo"))}</button></div>`
        : `<div class="integrity-group-actions"><button type="button" class="btn btn-sm" data-integrity-clean="${code}">${escapeHtml(t("integrity.cleanBtn", { count: list.length }))}</button>`
          + `<span class="integrity-hint">${escapeHtml(t("integrity.cleanHint"))}</span></div>`;
    }
    html.push(`<details class="integrity-group is-${escapeHtml(head.severity || "warning")}"${canClean || list.length <= GROUP_OPEN_MAX ? " open" : ""}>`
      + `<summary><span class="integrity-group-msg">${escapeHtml(head.message || head.code || "")}</span>`
      + `<span class="integrity-group-count">${list.length}</span></summary>`
      + `<ul class="integrity-group-files">${items}</ul>${actions}</details>`);
  }
  return html.join("") + issueListHtml(single);
}

function renderSummary(s) {
  const sumEl = $("integrity-summary");
  if (!sumEl) return;
  const summ = (s && s.summary) || {};
  const total = Number(summ.total || 0);
  if (!s || (s.phase === "idle" && !s.running)) {
    sumEl.innerHTML = `<span class="integrity-stat">${escapeHtml(t("integrity.idleHint"))}</span>`;
    return;
  }
  const pills = [
    `<span class="integrity-stat">${escapeHtml(t("integrity.statTotal", { count: total }))}</span>`,
    `<span class="integrity-stat is-ok">${escapeHtml(t("integrity.statOk", { count: Number(summ.ok || 0) }))}</span>`,
  ];
  const warnN = Number(summ.warning || 0);
  const errN = Number(summ.error || 0);
  const unavailN = Number(summ.unavailable || 0);
  const extraN = Number(summ.extras || 0) + Number(summ.intents || 0) + Number(summ.index_errors || 0);
  if (warnN) pills.push(`<span class="integrity-stat is-warn">${escapeHtml(t("integrity.statWarn", { count: warnN }))}</span>`);
  if (errN) pills.push(`<span class="integrity-stat is-err">${escapeHtml(t("integrity.statErr", { count: errN }))}</span>`);
  if (unavailN) pills.push(`<span class="integrity-stat is-unavail">${escapeHtml(t("integrity.statUnavail", { count: unavailN }))}</span>`);
  if (extraN) pills.push(`<span class="integrity-stat is-warn">${escapeHtml(t("integrity.statExtra", { count: extraN }))}</span>`);
  sumEl.innerHTML = pills.join("");
}

function syncTabCount(s) {
  const badge = $("tab-order-integrity-count");
  if (!badge) return;
  const summ = (s && s.summary) || {};
  const problemN = Number(summ.warning || 0)
    + Number(summ.error || 0)
    + Number(summ.unavailable || 0)
    + Number(summ.extras || 0)
    + Number(summ.intents || 0)
    + Number(summ.index_errors || 0);
  badge.textContent = String(problemN);
  badge.classList.toggle("hidden", problemN === 0);
}

function render() {
  const s = view.report;
  const body = $("integrity-body");
  const sub = $("lib-order-subtitle");
  const bar = $("integrity-bar");
  const prog = $("integrity-progress");
  const progText = $("integrity-progress-text");
  const startBtn = $("btn-integrity-start");
  const cancelBtn = $("btn-integrity-cancel");
  const footInfo = $("integrity-foot-info");
  if (!body) return;

  const running = Boolean(s && s.running);
  const cancelling = Boolean(s && s.cancelling);
  const done = Number((s && s.done) || 0);
  const total = Number((s && s.total) || 0);
  const panel = $("panel-order-integrity");
  const active = !panel || !panel.classList.contains("hidden");

  if (sub && active) {
    if (running) {
      sub.textContent = total
        ? t("integrity.subProgress", { done, total })
        : t("integrity.subScanning");
    } else if (s && s.cancelled) {
      sub.textContent = t("integrity.subCancelled");
    } else if (s && s.phase === "done") {
      sub.textContent = t("integrity.subDone", { books: tp("plural.books", total) });
    } else {
      sub.textContent = t("integrity.subIdle");
    }
  }

  if (bar && prog && progText) {
    bar.classList.toggle("hidden", !running);
    if (running) {
      if (total > 0) {
        prog.max = total;
        prog.value = Math.min(done, total);
      } else {
        prog.removeAttribute("value");
      }
      progText.textContent = cancelling
        ? t("integrity.cancelling")
        : (total > 0 ? `${done} / ${total}` : t("integrity.subScanning"));
    }
  }

  if (startBtn) {
    startBtn.disabled = running || view.starting;
    startBtn.textContent = running ? t("integrity.checking") : (s && s.phase === "done" ? t("integrity.recheck") : t("integrity.start"));
  }
  if (cancelBtn) {
    cancelBtn.classList.toggle("hidden", !running);
    cancelBtn.disabled = cancelling;
  }

  const filterSeg = $("integrity-filter-seg");
  if (filterSeg) {
    filterSeg.querySelectorAll("[data-integrity-filter]").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.integrityFilter === view.filter);
    });
  }

  renderSummary(s);
  syncTabCount(s);

  if (footInfo) {
    footInfo.textContent = s && s.error ? String(s.error) : "";
  }

  if (!s || (s.phase === "idle" && !running)) {
    body.innerHTML = `<div class="metafix-empty">${escapeHtml(t("integrity.emptyIdle"))}</div>`;
    return;
  }

  const chunks = [];
  const indexIssues = Array.isArray(s.index_issues) ? s.index_issues : [];
  if (indexIssues.length) {
    chunks.push(
      `<section class="integrity-section">`
      + `<h3 class="integrity-sec-title">${escapeHtml(t("integrity.secIndex"))}</h3>`
      + issueListHtml(indexIssues)
      + `</section>`
    );
  }

  const books = Array.isArray(s.books) ? s.books : [];
  const visibleBooks = view.filter === "issues"
    ? books.filter((b) => b.status !== "ok")
    : books;
  if (visibleBooks.length) {
    chunks.push(
      `<section class="integrity-section">`
      + `<h3 class="integrity-sec-title">${escapeHtml(t("integrity.secBooks"))}</h3>`
      + visibleBooks.map((b) => {
        const metaParts = [b.author_display || t("mrev.noAuthorVal"), String(b.out_format || "").toUpperCase()];
        if (!b.finalized) metaParts.push(t("integrity.tagDraft"));
        if (b.source_missing) metaParts.push(t("integrity.tagSourceMissing"));
        return `<div class="integrity-book-row">`
          + `<div class="integrity-book-head">`
          + `<div class="integrity-book-info">`
          + `<span class="integrity-book-title">${escapeHtml(b.title || t("lib.untitled"))}</span>`
          + `<span class="integrity-book-meta">${escapeHtml(metaParts.filter(Boolean).join(" · "))}</span>`
          + `</div>`
          + statusBadge(b.status)
          + `</div>`
          + issueListHtml(b.issues)
          + `</div>`;
      }).join("")
      + `</section>`
    );
  }

  const extras = Array.isArray(s.extras) ? s.extras : [];
  if (extras.length) {
    chunks.push(
      `<section class="integrity-section">`
      + `<h3 class="integrity-sec-title">${escapeHtml(t("integrity.secExtras"))}</h3>`
      + groupedIssuesHtml(extras)
      + `</section>`
    );
  }

  const intents = Array.isArray(s.intents) ? s.intents : [];
  if (intents.length) {
    chunks.push(
      `<section class="integrity-section">`
      + `<h3 class="integrity-sec-title">${escapeHtml(t("integrity.secIntents"))}</h3>`
      + issueListHtml(intents)
      + `</section>`
    );
  }

  if (!chunks.length) {
    if (running) {
      body.innerHTML = `<div class="metafix-empty"><span class="metafix-spinner" aria-hidden="true"></span><span>${escapeHtml(t("integrity.subScanning"))}</span></div>`;
    } else if (s.cancelled) {
      body.innerHTML = `<div class="metafix-empty">${escapeHtml(t("integrity.emptyCancelled"))}</div>`;
    } else {
      body.innerHTML = `<div class="metafix-empty">${escapeHtml(t("integrity.emptyAllOk"))}</div>`;
    }
    return;
  }

  body.innerHTML = chunks.join("");
}

export function rerenderIntegrityIfOpen() {
  if (isIntegrityOpen()) render();
}

export async function openIntegrityTab() {
  render();
  if (!api() || !api().get_integrity_check) return;
  const res = await api().get_integrity_check();
  if (!isIntegrityOpen()) return;
  if (res && res.ok) {
    view.report = res;
    render();
    if (res.running) schedulePoll();
  }
}

export async function startIntegrityScan() {
  if (view.starting || !api() || !api().start_integrity_check) return;
  view.starting = true;
  render();
  try {
    const res = await api().start_integrity_check(null);
    if (res && res.ok) {
      view.report = res;
      render();
      if (res.running) schedulePoll();
    } else if (res && res.message) {
      view.hooks.toast(res.message, "warn");
    }
  } finally {
    view.starting = false;
    render();
  }
}

export async function cancelIntegrityScan() {
  if (!api() || !api().cancel_integrity_check) return;
  const res = await api().cancel_integrity_check();
  if (res && res.ok) {
    view.report = res;
    render();
  }
}

function pathsForCode(code) {
  const extras = (view.report && Array.isArray(view.report.extras)) ? view.report.extras : [];
  return extras.filter((x) => x.code === code && x.path).map((x) => x.path);
}

async function runCleanup(code) {
  const paths = pathsForCode(code);
  if (!paths.length || view.busy || !api() || !api().integrity_cleanup) return;
  view.busy = true;
  render();
  try {
    const res = await api().integrity_cleanup(paths);
    if (res && res.ok) {
      const n = Array.isArray(res.moved) ? res.moved.length : 0;
      const bad = Array.isArray(res.errors) ? res.errors.length : 0;
      view.hooks.toast(t(bad ? "integrity.cleanedPartial" : "integrity.cleanedToast", { count: n, errors: bad }), bad ? "warn" : "ok");
    } else {
      view.hooks.toast((res && res.message) || t("integrity.cleanFail"), "warn");
    }
  } finally {
    view.busy = false;
    view.confirm = "";
  }
  await startIntegrityScan();
}

export function initIntegrityUi(hooks = {}) {
  view.hooks = { ...view.hooks, ...hooks };
  const body = $("integrity-body");
  if (body) {
    body.addEventListener("click", async (e) => {
      const reveal = e.target.closest("[data-integrity-reveal]");
      if (reveal) {
        e.preventDefault();
        if (api() && api().integrity_reveal) await api().integrity_reveal(reveal.dataset.integrityReveal);
        return;
      }
      const ask = e.target.closest("[data-integrity-clean]");
      if (ask) {
        e.preventDefault();
        view.confirm = ask.dataset.integrityClean;
        render();
        return;
      }
      const yes = e.target.closest("[data-integrity-clean-yes]");
      if (yes) {
        e.preventDefault();
        await runCleanup(yes.dataset.integrityCleanYes);
        return;
      }
      if (e.target.closest("[data-integrity-clean-no]")) {
        e.preventDefault();
        view.confirm = "";
        render();
      }
    });
  }
  const startBtn = $("btn-integrity-start");
  if (startBtn) startBtn.addEventListener("click", () => startIntegrityScan());
  const cancelBtn = $("btn-integrity-cancel");
  if (cancelBtn) cancelBtn.addEventListener("click", () => cancelIntegrityScan());
  const filterSeg = $("integrity-filter-seg");
  if (filterSeg) {
    filterSeg.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-integrity-filter]");
      if (!btn) return;
      view.filter = btn.dataset.integrityFilter === "all" ? "all" : "issues";
      render();
    });
  }
}
