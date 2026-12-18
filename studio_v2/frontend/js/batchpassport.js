/* Модуль batchpassport.js — «Паспорт пачки»: плашка над очередью и окно результатов фонового аудита
   названий/авторов (Было → Стало, причина, правка, «Применить выбранные»). Тот же экран подтверждает
   паспорта перед «Сохранить все готовые». Данные хранятся на сервере (/api/queue/metadata-audit/*). */
"use strict";

import { $, state } from "./state.js";
import { api } from "./api.js";
import { icon } from "./icons.js";
import { escapeHtml } from "./utils.js";
import { t } from "./i18n.js";

const AUTO_CHECK_CONFIDENCE = 0.6;
const PASSPORT_FIELDS = ["title", "author", "series", "series_no"];

const view = {
  mode: "audit", // audit | confirm
  rows: [],
  conflicts: [],
  checked: new Set(),
  choices: new Map(),
  edits: new Map(),
  editingId: null,
  applying: false,
  dismissedCount: -1,
  snap: null,
  pendingSnap: null,
  modalSession: 0,
  hooks: { toast: () => {}, onApplied: () => {}, onFinalized: () => {} },
};

function authorText(a) {
  const s = String(a || "").trim();
  return s || t("mrev.noAuthorVal");
}

function seriesText(p) {
  const s = String((p && p.series) || "").trim();
  if (!s) return "";
  return p.series_no ? `${s} · №${p.series_no}` : s;
}

function kindLabel(kind) {
  const map = {
    clean_title: "bpass.kind.cleanTitle",
    wrong_author: "bpass.kind.wrongAuthor",
    missing_author: "bpass.kind.missingAuthor",
    author_variant: "bpass.kind.authorVariant",
    series_detected: "bpass.kind.series",
    format_conflict: "bpass.kind.formatConflict",
  };
  return map[kind] ? t(map[kind]) : "";
}

function confidenceText(r) {
  if (r.origin === "local") return t("mfix.confFile");
  const c = Number(r.confidence || 0);
  if (r.origin === "duplicate") return t("bpass.confDuplicate");
  if (c >= 0.8) return t("mfix.confAiHigh");
  if (c >= 0.6) return t("mfix.confAiMed");
  return t("mfix.confAiLow");
}

function rowsFromSuggestions(snap) {
  return (snap.suggestions || []).map((s) => ({
    item_id: s.item_id,
    revision: s.revision,
    entry_id: "",
    name: s.name || "",
    kind: s.kind,
    origin: s.origin,
    confidence: s.confidence,
    reason: s.reason || "",
    current: s.current || {},
    proposed: s.proposed || {},
    conflict_id: s.conflict_id || "",
  }));
}

function rowsFromNeedsPassport(list) {
  return (list || []).map((r) => ({
    item_id: r.item_id,
    entry_id: r.entry_id || "",
    name: r.name || "",
    kind: r.kind || "",
    origin: r.kind ? "ai" : "local",
    confidence: 1,
    reason: r.note || "",
    current: r.current || {},
    proposed: r.proposed || {},
    conflict_id: "",
  }));
}

function rowKey(r) {
  return r.item_id || r.entry_id;
}

function valuesOf(r) {
  const ed = view.edits.get(rowKey(r));
  return { ...r.current, ...r.proposed, ...ed?.fields };
}

function fieldValue(field, value) {
  const text = String(value ?? "").trim();
  if (field === "series_no") return text ? Number(text) : null;
  return text;
}

function conflictBadge(r) {
  if (!r.conflict_id) return "";
  const c = (view.conflicts || []).find((x) => x.conflict_id === r.conflict_id);
  if (!c) return "";
  const fmts = Array.from(new Set(Object.values(c.formats || {}).filter(Boolean))).map((f) => String(f).toUpperCase());
  return `<span class="bpass-badge" title="${escapeHtml(t("bpass.conflictTitle"))}">${escapeHtml(fmts.join(" · ") || t("bpass.conflictShort"))}</span>`;
}

function rowHtml(r) {
  const key = rowKey(r);
  const cur = r.current || {};
  const v = valuesOf(r);
  const titleChanged = String(v.title || "").trim() !== String(cur.title || "").trim();
  const authorChanged = String(v.author || "").trim() !== String(cur.author || "").trim() && Boolean(String(v.author || "").trim());
  const was = `<div class="metafix-was"><span class="metafix-title">${escapeHtml(cur.title || t("lib.untitled"))}</span>`
    + `<span class="metafix-author">${escapeHtml(authorText(cur.author))}</span>`
    + (seriesText(cur) ? `<span class="metafix-series">${escapeHtml(seriesText(cur))}</span>` : "")
    + `</div>`;
  let will;
  if (view.editingId === key) {
    will = `<div class="metafix-will metafix-inline-edit" data-bpass-editor="${escapeHtml(key)}">`
      + `<input type="text" class="input input-xs metafix-inline-input" data-bpass-field="title" value="${escapeHtml(v.title)}" placeholder="${escapeHtml(t("mfix.fieldTitlePh"))}">`
      + `<div class="metafix-inline-row">`
      + `<input type="text" class="input input-xs metafix-inline-input" data-bpass-field="author" list="lib-authors-datalist" value="${escapeHtml(v.author)}" placeholder="${escapeHtml(t("mfix.fieldAuthorPh"))}">`
      + `<button type="button" class="btn btn-primary btn-xs" data-bpass-edit-save="${escapeHtml(key)}" title="${escapeHtml(t("mfix.editSaveTitle"))}" aria-label="${escapeHtml(t("mfix.editSaveTitle"))}">${icon("check", "xs")}</button>`
      + `<button type="button" class="btn btn-ghost btn-xs" data-bpass-edit-cancel="${escapeHtml(key)}" title="${escapeHtml(t("mfix.editCancelTitle"))}" aria-label="${escapeHtml(t("mfix.editCancelTitle"))}">${icon("close", "xs")}</button>`
      + `</div></div>`;
  } else {
    will = `<div class="metafix-will">`
      + `<div class="metafix-will-head"><span class="metafix-title${titleChanged ? " is-new" : ""}">${escapeHtml(v.title)}</span>`
      + `<button type="button" class="btn-icon btn-xs metafix-edit-btn" data-bpass-edit="${escapeHtml(key)}" title="${escapeHtml(t("mfix.editManualTitle"))}" aria-label="${escapeHtml(t("mfix.editManualTitle"))}">${icon("pencil", "xs")}</button></div>`
      + `<span class="metafix-author${authorChanged ? " is-new" : ""}">${escapeHtml(authorText(v.author || cur.author))}</span>`
      + (seriesText({ series: v.series, series_no: v.series_no }) ? `<span class="metafix-series">${escapeHtml(seriesText({ series: v.series, series_no: v.series_no }))}</span>` : "")
      + `</div>`;
  }
  const kind = kindLabel(r.kind);
  const checked = view.checked.has(key) ? " checked" : "";
  const weak = r.origin === "ai" && Number(r.confidence || 0) < AUTO_CHECK_CONFIDENCE;
  return `<div class="metafix-row bpass-row" data-bpass-id="${escapeHtml(key)}">
    <input type="checkbox" class="metafix-check" data-bpass-check="${escapeHtml(key)}"${checked}>
    ${was}
    <span class="metafix-arrow" aria-hidden="true">${icon("chevron-right", "sm")}</span>
    ${will}
    <div class="metafix-meta-col">
      ${kind ? `<span class="bpass-kind">${escapeHtml(kind)}</span>` : ""}
      ${view.mode === "audit" ? `<span class="metafix-conf${weak ? " is-weak" : ""}">${escapeHtml(confidenceText(r))}</span>` : ""}
      ${conflictBadge(r)}
    </div>
    <div class="bpass-note">${escapeHtml(r.name ? `${r.name}` : "")}${r.reason ? `${r.name ? " — " : ""}${escapeHtml(r.reason)}` : ""}</div>
  </div>`;
}

function renderModal() {
  const body = $("batchpass-body");
  if (!body) return;
  const rows = view.rows;
  const sub = $("batchpass-subtitle");
  const note = $("batchpass-note");
  const snap = view.snap || {};
  if (view.mode === "confirm") {
    sub.textContent = t("bpass.confirmSub", { count: rows.length });
    note.textContent = t("bpass.confirmNote");
    note.classList.remove("hidden");
  } else {
    sub.textContent = snap.running ? t("bpass.checking") : t("bpass.foundSub", { count: rows.length });
    const notes = [];
    if (!snap.ai_used) notes.push(t("bpass.noAiNote"));
    if (snap.partial) notes.push(t("bpass.partialNote"));
    note.innerHTML = notes.map((x) => `<p>${escapeHtml(x)}</p>`).join("");
    note.classList.toggle("hidden", !notes.length);
  }
  if (!rows.length) {
    body.innerHTML = `<div class="metafix-empty">${snap.running && view.mode === "audit"
      ? `<span class="metafix-spinner" aria-hidden="true"></span><span>${escapeHtml(t("bpass.checking"))}</span>`
      : escapeHtml(t("bpass.nothing"))}</div>`;
  } else {
    body.innerHTML = rows.map(rowHtml).join("");
  }
  syncFooter();
}

function syncFooter() {
  const rows = view.rows;
  const n = rows.filter((r) => view.checked.has(rowKey(r))).length;
  const btn = $("btn-batchpass-apply");
  const confirm = view.mode === "confirm";
  btn.disabled = view.applying || view.editingId !== null || (!confirm && !n) || (confirm && !rows.length);
  if (confirm) btn.textContent = t("bpass.confirmApply", { count: rows.length });
  else btn.textContent = n ? t("bpass.applyCount", { count: n }) : t("bpass.apply");
  const all = $("batchpass-select-all");
  all.disabled = !rows.length;
  all.checked = Boolean(rows.length) && n === rows.length;
  all.indeterminate = n > 0 && n < rows.length;
  $("btn-batchpass-cancel").classList.toggle("hidden", !confirm);
  const weak = rows.filter((r) => r.origin === "ai" && Number(r.confidence || 0) < AUTO_CHECK_CONFIDENCE
    || r.kind === "format_conflict").length;
  $("batchpass-foot-info").textContent = !confirm && weak ? t("mfix.weakNote", { count: weak }) : "";
}

function defaultChecked(r) {
  if (view.mode === "confirm") return true;
  if (r.kind === "format_conflict") return false;
  return r.origin === "local" || Number(r.confidence || 0) >= AUTO_CHECK_CONFIDENCE;
}

function setRows(rows) {
  view.checked.clear();
  view.rows = rows.map((r) => {
    const key = rowKey(r);
    const edit = view.edits.get(key);
    if (edit && edit.revision !== r.revision) view.edits.delete(key);
    const choice = view.choices.get(key);
    if (choice && choice.revision === r.revision) {
      if (choice.checked) view.checked.add(key);
      // Оставляем выбранное предложение, пока паспорт, на котором оно основано, актуален.
      if (choice.checked) return choice.row;
    } else if (!choice && defaultChecked(r)) {
      view.checked.add(key);
    }
    return r;
  });
}

function chooseRow(r, checked) {
  const key = rowKey(r);
  view.choices.set(key, { revision: r.revision, checked, row: r });
  if (checked) view.checked.add(key);
  else view.checked.delete(key);
}

export function isBatchPassportOpen() {
  const m = $("modal-batchpass");
  return Boolean(m && !m.classList.contains("hidden"));
}

function showModal() {
  $("modal-batchpass").classList.remove("hidden");
}

export function closeBatchPassport() {
  const m = $("modal-batchpass");
  if (m) m.classList.add("hidden");
  view.editingId = null;
  view.mode = "audit";
  view.modalSession += 1;
  view.pendingSnap = null;
}

function acceptSnapshot(snap) {
  if ((snap.snapshot_id || 0) < (view.snap?.snapshot_id || 0)) return false;
  view.snap = snap;
  updateAuditBar(snap);
  return true;
}

function renderAuditSnapshot(snap) {
  if (view.editingId !== null || view.applying) {
    view.pendingSnap = snap;
    return;
  }
  view.pendingSnap = null;
  view.conflicts = snap.conflicts || [];
  if (!snap.ai_used) {
    for (const [key, choice] of view.choices) {
      if (choice.row.origin === "ai") {
        view.choices.delete(key);
        view.edits.delete(key);
      }
    }
  }
  setRows(rowsFromSuggestions(snap));
  renderModal();
}

function finishEditing() {
  view.editingId = null;
  if (view.pendingSnap) renderAuditSnapshot(view.pendingSnap);
  else renderModal();
}

async function refreshSnapshot() {
  if (!api() || !api().get_queue_metadata_audit) return null;
  const res = await api().get_queue_metadata_audit();
  return res?.ok && acceptSnapshot(res) ? res : null;
}

/** Плашка над очередью: «Найдены N уточнения — проверить». Ненавязчивая, закрывается крестиком. */
export function updateAuditBar(snap) {
  const bar = $("queue-audit-bar");
  if (!bar) return;
  const count = Number((snap && snap.count) || 0);
  const running = Boolean(snap && snap.running);
  if (count > view.dismissedCount && view.dismissedCount >= 0 && count > 0 && count !== view.dismissedCount) {
    view.dismissedCount = -1; // появились новые — показываем снова
  }
  const dismissed = view.dismissedCount >= 0 && count <= view.dismissedCount;
  const showFound = count > 0 && !dismissed;
  const showRunning = running && count === 0;
  bar.classList.toggle("hidden", !(showFound || showRunning));
  $("queue-audit-spinner").classList.toggle("hidden", !running);
  $("btn-queue-audit-open").classList.toggle("hidden", !showFound);
  $("btn-queue-audit-dismiss").classList.toggle("hidden", !showFound);
  $("queue-audit-text").textContent = showFound
    ? t("bpass.banner", { count })
    : (showRunning ? t("bpass.checking") : "");
}

/** Событие SSE ``queue_meta_audit`` (прогресс и итог фонового аудита). */
export function handleQueueAuditEvent(ev) {
  if (!acceptSnapshot({ ...(view.snap || {}), ...ev })) return;
  if (isBatchPassportOpen() && view.mode === "audit") {
    const session = view.modalSession;
    refreshSnapshot().then((s) => {
      if (s && session === view.modalSession) renderAuditSnapshot(s);
    }).catch(() => {});
  }
}

export async function openBatchPassport() {
  view.mode = "audit";
  view.editingId = null;
  view.edits = new Map();
  view.checked = new Set();
  view.choices = new Map();
  view.pendingSnap = null;
  view.rows = [];
  view.snap = view.snap || {};
  showModal();
  renderModal();
  const session = ++view.modalSession;
  const s = await refreshSnapshot();
  if (s && session === view.modalSession) renderAuditSnapshot(s);
}

/** «Сохранить все готовые»: книги с неподтверждённым паспортом — подтвердить и сохранить. */
export function openBatchPassportConfirm(needsPassport) {
  view.mode = "confirm";
  view.editingId = null;
  view.edits = new Map();
  view.checked = new Set();
  view.choices = new Map();
  view.pendingSnap = null;
  view.modalSession += 1;
  view.rows = [];
  view.snap = view.snap || {};
  setRows(rowsFromNeedsPassport(needsPassport));
  showModal();
  renderModal();
}

function collectPayload() {
  const confirm = view.mode === "confirm";
  const out = [];
  for (const r of view.rows) {
    const key = rowKey(r);
    const use = view.checked.has(key);
    if (!confirm && !use) continue;
    const cur = r.current || {};
    const row = {};
    if (use) {
      const v = valuesOf(r);
      for (const field of PASSPORT_FIELDS) {
        const value = fieldValue(field, v[field]);
        if (value !== fieldValue(field, cur[field])) row[field] = value;
      }
    }
    if (!confirm && r.revision != null) row.revision = r.revision;
    if (r.item_id) row.item_id = r.item_id;
    if (r.entry_id) row.entry_id = r.entry_id;
    out.push(row);
  }
  return out;
}

async function applyRows() {
  if (view.applying || view.editingId !== null || !api() || !api().apply_queue_metadata_audit) return;
  const confirm = view.mode === "confirm";
  const items = collectPayload();
  if (!items.length && !confirm) return;
  view.applying = true;
  const session = view.modalSession;
  syncFooter();
  try {
    const res = await api().apply_queue_metadata_audit(items, confirm, state.saveMode);
    if (!res || !res.ok) {
      view.hooks.toast(t("bpass.applyError"), "warn");
      return;
    }
    view.hooks.onApplied(res);
    const bad = (res.results || []).filter((x) => !x.ok);
    if (confirm) {
      if (session === view.modalSession) closeBatchPassport();
      if (res.finalize) view.hooks.onFinalized(res.finalize);
      if (bad.length) view.hooks.toast(t("bpass.someFailed", { count: bad.length }), "warn");
      return;
    }
    view.hooks.toast(t("bpass.appliedToast", { count: Number(res.applied || 0) }), res.applied ? "ok" : "warn");
    if (bad.length) view.hooks.toast(t("bpass.someFailed", { count: bad.length }), "warn");
    if (session !== view.modalSession) return;
    for (const r of res.results || []) {
      if (r.ok || r.code === "stale") {
        view.edits.delete(r.item_id);
        view.choices.delete(r.item_id);
      }
    }
    if (res.audit && acceptSnapshot(res.audit)) view.pendingSnap = res.audit;
    else {
      const snap = await refreshSnapshot();
      if (snap && session === view.modalSession) view.pendingSnap = snap;
    }
  } finally {
    view.applying = false;
    if (isBatchPassportOpen()) {
      if (view.pendingSnap) renderAuditSnapshot(view.pendingSnap);
      else syncFooter();
      if (session === view.modalSession && !view.rows.length && !view.snap?.running) closeBatchPassport();
    }
  }
}

export function initBatchPassportUi(hooks) {
  view.hooks = { ...view.hooks, ...(hooks || {}) };
  const open = $("btn-queue-audit-open");
  if (open) open.addEventListener("click", () => openBatchPassport());
  const dismiss = $("btn-queue-audit-dismiss");
  if (dismiss) {
    dismiss.addEventListener("click", () => {
      view.dismissedCount = Number((view.snap && view.snap.count) || 0);
      updateAuditBar(view.snap || {});
    });
  }
  const close = $("btn-close-batchpass");
  if (close) close.addEventListener("click", closeBatchPassport);
  const cancel = $("btn-batchpass-cancel");
  if (cancel) {
    cancel.addEventListener("click", () => {
      closeBatchPassport();
      view.hooks.toast(t("bpass.cancelledToast"), "info");
    });
  }
  const modal = $("modal-batchpass");
  if (modal) {
    modal.addEventListener("click", (e) => {
      if (e.target === modal) closeBatchPassport();
    });
  }
  const body = $("batchpass-body");
  if (body) {
    const saveInline = (key) => {
      const editor = body.querySelector(`[data-bpass-editor="${CSS.escape(key)}"]`);
      if (!editor) return;
      const title = String((editor.querySelector('[data-bpass-field="title"]') || {}).value || "").trim();
      const author = String((editor.querySelector('[data-bpass-field="author"]') || {}).value || "").trim();
      if (!title) {
        view.hooks.toast(t("mrev.errTitleEmpty"), "warn");
        return;
      }
      const r = view.rows.find((row) => rowKey(row) === key);
      if (!r) return;
      view.edits.set(key, { revision: r.revision, fields: { title, author } });
      chooseRow(r, true);
      finishEditing();
    };
    body.addEventListener("change", (e) => {
      const cb = e.target.closest("[data-bpass-check]");
      if (!cb) return;
      const r = view.rows.find((row) => rowKey(row) === cb.dataset.bpassCheck);
      if (r) chooseRow(r, cb.checked);
      syncFooter();
    });
    body.addEventListener("click", (e) => {
      const edit = e.target.closest("[data-bpass-edit]");
      if (edit) {
        e.preventDefault();
        view.editingId = edit.dataset.bpassEdit;
        renderModal();
        const inp = body.querySelector(`[data-bpass-editor="${CSS.escape(view.editingId)}"] [data-bpass-field="title"]`);
        if (inp) inp.focus();
        return;
      }
      const save = e.target.closest("[data-bpass-edit-save]");
      if (save) {
        e.preventDefault();
        saveInline(save.dataset.bpassEditSave);
        return;
      }
      if (e.target.closest("[data-bpass-edit-cancel]")) {
        e.preventDefault();
        finishEditing();
      }
    });
    body.addEventListener("keydown", (e) => {
      const editor = e.target.closest("[data-bpass-editor]");
      if (!editor) return;
      if (e.key === "Enter") {
        e.preventDefault();
        saveInline(editor.dataset.bpassEditor);
      } else if (e.key === "Escape") {
        e.preventDefault();
        finishEditing();
      }
    });
  }
  const all = $("batchpass-select-all");
  if (all) {
    all.addEventListener("change", () => {
      for (const r of view.rows) chooseRow(r, all.checked);
      for (const cb of body.querySelectorAll("[data-bpass-check]")) cb.checked = all.checked;
      syncFooter();
    });
  }
  const apply = $("btn-batchpass-apply");
  if (apply) apply.addEventListener("click", applyRows);
  // После перезагрузки окна аудит мог уже завершиться на сервере: подхватываем его итог
  setTimeout(() => {
    refreshSnapshot().catch(() => {});
  }, 1200);
}
