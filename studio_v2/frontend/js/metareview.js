/* Модуль metareview.js — окно «Данные книги» перед сохранением (этап F).
   Открывается ТОЛЬКО из кнопки «Сохранить» конкретной книги (см. saveCurrent в main.js), никогда сам.
   Предложение хранится на сервере; сюда приходят показываемые значения и token, обратно уходят
   только значения, которые ввёл пользователь (четыре поля). */
"use strict";

import { $ } from "./state.js";
import { api } from "./api.js";
import { escapeHtml } from "./utils.js";
import { t } from "./i18n.js";

const MAX_LEN = 300;
const MAX_NO = 9999;

const FIELD_KEYS = [
  { key: "title", labelKey: "mrev.fieldTitle", phKey: "mrev.fieldTitlePh" },
  { key: "author", labelKey: "mrev.fieldAuthor", phKey: "mrev.fieldAuthorPh" },
  { key: "series", labelKey: "mrev.fieldSeries", phKey: "mrev.fieldSeriesPh" },
  { key: "series_no", labelKey: "mrev.fieldSeriesNo", phKey: "", numeric: true },
];

function sourceLabel(src) {
  const map = {
    text: "mrev.srcText",
    filename: "mrev.srcFilename",
    clean: "mrev.srcClean",
    ai: "mrev.srcAi",
    library: "mrev.srcLibrary",
  };
  return map[src] ? t(map[src]) : src;
}

const view = {
  itemId: "",
  data: null,
  mode: "save", // "save" | "edit"
  saveMode: "",
  resolve: null,
  busy: false,
  noAsk: false,
  prevMode: "unverified",
  hooks: { toast: () => {}, onSettings: () => {} },
};

function asText(v) {
  return v === null || v === undefined ? "" : String(v);
}

function inputId(key) {
  return `metareview-in-${key.replace("_", "-")}`;
}

function currentOf(key) {
  const f = (view.data && view.data.fields && view.data.fields[key]) || {};
  return asText(f.current);
}

function sourceNote(f) {
  const parts = [];
  if (f.changed && f.source) parts.push(t("mrev.proposed", { source: sourceLabel(f.source) }));
  if (f.current_source === "pipeline_ai") parts.push(t("mrev.pipelineAiNote"));
  return parts.join(" · ");
}

function rowHtml(def) {
  const f = (view.data && view.data.fields && view.data.fields[def.key]) || {};
  const cur = asText(f.current);
  const val = asText(f.proposed !== undefined ? f.proposed : f.current);
  const curText = cur || (def.key === "author" ? t("mrev.noAuthorVal") : t("mrev.emptyVal"));
  const note = sourceNote(f);
  const id = inputId(def.key);
  const ph = def.phKey ? t(def.phKey) : "—";
  return `<div class="metareview-row${f.changed ? " is-proposed" : ""}" data-metareview-key="${def.key}">
    <label class="metareview-label" for="${id}">${escapeHtml(t(def.labelKey))}</label>
    <div class="metareview-field">
      <div class="metareview-input-line">
        <input id="${id}" class="input metareview-input${def.numeric ? " is-numeric" : ""}" type="text"
          ${def.numeric ? 'inputmode="numeric" autocomplete="off"' : 'autocomplete="off"'}
          ${def.key === "author" ? 'list="lib-authors-datalist"' : ""}
          maxlength="${def.numeric ? 4 : MAX_LEN + 20}" spellcheck="false"
          placeholder="${escapeHtml(ph)}" value="${escapeHtml(val)}" data-metareview-input="${def.key}">
        <button class="btn btn-ghost btn-xs metareview-undo hidden" type="button" data-metareview-undo="${def.key}" title="${escapeHtml(t("mrev.undoTitle"))}">${escapeHtml(t("mrev.undoBtn"))}</button>
      </div>
      <div class="metareview-meta">
        <span class="metareview-current">${escapeHtml(t("mrev.nowPrefix", { val: curText }))}</span>
        ${note ? `<span class="metareview-source">${escapeHtml(note)}</span>` : ""}
      </div>
      <div class="metareview-err hidden" data-metareview-err="${def.key}" role="alert"></div>
    </div>
  </div>`;
}

function readValues() {
  const out = {};
  for (const def of FIELD_KEYS) {
    const el = $(inputId(def.key));
    const raw = el ? el.value : "";
    out[def.key] = def.numeric ? raw.trim() : raw;
  }
  return out;
}

// Подсказки на месте; окончательная проверка — на сервере (sanitize_user_values)
function localErrors(v) {
  const errors = {};
  const clean = (s) => String(s || "").replace(/\s+/g, " ").trim();
  const title = clean(v.title);
  const author = clean(v.author);
  const series = clean(v.series);
  if (!title) errors.title = t("mrev.errTitleEmpty");
  for (const k of ["title", "author", "series"]) {
    if (clean(v[k]).length > MAX_LEN) errors[k] = t("mrev.errTooLong", { max: MAX_LEN });
  }
  if (author && author !== clean(currentOf("author")) && author.split(" ").length < 2 && !errors.author) {
    errors.author = t("mrev.errAuthorFull");
  }
  const no = String(v.series_no || "").trim();
  if (no) {
    if (!/^\d+$/.test(no) || Number(no) < 1 || Number(no) > MAX_NO) {
      errors.series_no = t("mrev.errSeriesNoRange");
    } else if (!series) {
      errors.series_no = t("mrev.errSeriesNoNeedsSeries");
    }
  }
  return errors;
}

function showErrors(errors) {
  for (const def of FIELD_KEYS) {
    const box = document.querySelector(`[data-metareview-err="${def.key}"]`);
    const input = $(inputId(def.key));
    const msg = errors && errors[def.key] ? String(errors[def.key]) : "";
    if (box) {
      box.textContent = msg;
      box.classList.toggle("hidden", !msg);
    }
    if (input) input.setAttribute("aria-invalid", msg ? "true" : "false");
  }
}

function syncUndo() {
  for (const def of FIELD_KEYS) {
    const btn = document.querySelector(`[data-metareview-undo="${def.key}"]`);
    const el = $(inputId(def.key));
    if (!btn || !el) continue;
    const same = el.value.replace(/\s+/g, " ").trim() === currentOf(def.key).trim();
    btn.classList.toggle("hidden", same);
  }
}

function setBusy(busy) {
  view.busy = busy;
  for (const id of ["btn-metareview-confirm", "btn-metareview-plain", "btn-metareview-cancel"]) {
    const b = $(id);
    if (b) b.disabled = busy;
  }
  const c = $("btn-metareview-confirm");
  if (c) {
    const idleLabel = view.mode === "edit" ? t("mrev.applyPassport") : t("mrev.confirm");
    c.textContent = busy ? t("mrev.saving") : idleLabel;
  }
}

function setFootError(text) {
  const el = $("metareview-error");
  if (!el) return;
  el.textContent = text || "";
  el.classList.toggle("hidden", !text);
}

function syncNoAsk() {
  const link = $("btn-metareview-noask");
  if (link) {
    link.textContent = view.noAsk ? t("mrev.askAgain") : t("mrev.noAsk");
    link.setAttribute("aria-pressed", String(view.noAsk));
  }
}

function render() {
  const d = view.data || {};
  const body = $("metareview-body");
  if (!body) return;
  body.innerHTML = FIELD_KEYS.map(rowHtml).join("");
  const sub = $("metareview-sub");
  const isEdit = view.mode === "edit";
  if (sub) {
    if (isEdit) sub.textContent = t("mrev.subEditOnly");
    else {
      sub.textContent = d.reason === "suspect" || d.reason === "pipeline_ai"
        ? t("mrev.subSuspect")
        : t("mrev.subDefault");
    }
  }
  const plainBtn = $("btn-metareview-plain");
  if (plainBtn) plainBtn.classList.toggle("hidden", isEdit);
  const aux = document.querySelector("#modal-metareview .metareview-aux");
  if (aux) aux.classList.toggle("hidden", isEdit);
  const notes = [];
  if (isEdit) {
    notes.push(t("mrev.noteEditOnly"));
  } else {
    const fileName = d.target && d.target.file_name ? `«${d.target.file_name}»` : t("mrev.noteFileFallback");
    notes.push(t("mrev.noteFile", { file: fileName }));
    if (d.ai && d.ai.used && d.ai.failed) notes.push(t("mrev.noteAiFailed"));
    else if (d.ai && d.ai.used) notes.push(t("mrev.noteAiOk"));
    for (const n of d.notes || []) notes.push(String(n));
  }
  const note = $("metareview-note");
  if (note) note.innerHTML = notes.map((txt) => `<p>${escapeHtml(txt)}</p>`).join("");
  showErrors({});
  setFootError("");
  syncUndo();
  syncNoAsk();
}

export function rerenderMetaReviewIfOpen() {
  if (isMetaReviewOpen() && view.data) render();
}

export function isMetaReviewOpen() {
  const m = $("modal-metareview");
  return Boolean(m && !m.classList.contains("hidden"));
}

function finish(result) {
  const m = $("modal-metareview");
  if (m) m.classList.add("hidden");
  const resolve = view.resolve;
  view.resolve = null;
  view.data = null;
  setBusy(false);
  if (resolve) resolve(result);
}

export function closeMetaReview() {
  if (!isMetaReviewOpen() || view.busy) return;
  finish({ action: "cancel" });
}

/** Открывает окно для книги itemId. Возвращает Promise:
 *  { action: "confirmed", res } — сохранено с новыми данными;
 *  { action: "plain", token }  — «Сохранить без изменений» (сохраняет вызывающий);
 *  { action: "cancel" }        — ничего не сохранять;
 *  { action: "stale" }         — данные книги изменились, окно нужно открыть заново. */
export function openMetaReview(itemId, data, opts) {
  if (view.resolve) finish({ action: "cancel" });
  view.itemId = String(itemId || "");
  view.data = data || {};
  view.mode = (opts && opts.mode) === "edit" ? "edit" : "save";
  view.saveMode = (opts && opts.saveMode) || "";
  view.prevMode = view.data.setting === "always" ? "always" : "unverified";
  view.noAsk = false;
  setBusy(false);
  render();
  const m = $("modal-metareview");
  if (m) m.classList.remove("hidden");
  const first = $(inputId("title"));
  if (first) setTimeout(() => first.focus(), 0);
  return new Promise((resolve) => {
    view.resolve = resolve;
  });
}

async function confirmSave() {
  if (view.busy || !view.data) return;
  const values = readValues();
  const errors = localErrors(values);
  showErrors(errors);
  if (Object.keys(errors).length) {
    const firstKey = FIELD_KEYS.find((f) => errors[f.key]);
    if (firstKey && $(inputId(firstKey.key))) $(inputId(firstKey.key)).focus();
    return;
  }
  setFootError("");
  setBusy(true);
  let res = null;
  const payload = {
    title: values.title,
    author: values.author,
    series: values.series,
    series_no: values.series_no === "" ? null : Number(values.series_no),
  };
  try {
    if (view.mode === "edit") {
      res = await api().update_item_passport(view.itemId, payload);
    } else {
      res = await api().confirm_metadata_and_save(view.itemId, view.data.token, payload, view.saveMode);
    }
  } catch (_e) {
    res = null;
  }
  setBusy(false);
  if (res && res.ok) {
    finish({ action: view.mode === "edit" ? "edited" : "confirmed", res });
    return;
  }
  if (res && res.code === "invalid_values") {
    showErrors(res.errors || {});
    return;
  }
  if (res && res.code === "stale_proposal") {
    finish({ action: "stale", message: res.message });
    return;
  }
  setFootError((res && res.message) || t("mrev.saveFailed"));
}

function saveWithoutChanges() {
  if (view.busy || !view.data) return;
  finish({ action: "plain", token: String(view.data.token || "") });
}

async function toggleNoAsk() {
  if (!api() || !api().save_settings) return;
  const next = !view.noAsk;
  // «Не спрашивать» → off; «Снова спрашивать» → прежний режим окна (unverified | always)
  const back = view.prevMode === "always" ? "always" : "unverified";
  const res = await api().save_settings({ metadata_review_on_save: next ? "off" : back });
  if (res && res.ok) {
    view.noAsk = next;
    syncNoAsk();
    view.hooks.onSettings(res.settings);
    view.hooks.toast(
      next ? t("mrev.noAskOnToast") : t("mrev.noAskOffToast"),
      "info"
    );
  }
}

export function initMetaReviewUi(hooks) {
  view.hooks = { ...view.hooks, ...(hooks || {}) };
  const modal = $("modal-metareview");
  if (!modal) return;
  modal.addEventListener("click", (e) => {
    if (e.target === modal) closeMetaReview();
  });
  const close = $("btn-close-metareview");
  if (close) close.addEventListener("click", closeMetaReview);
  const cancel = $("btn-metareview-cancel");
  if (cancel) cancel.addEventListener("click", closeMetaReview);
  const confirmBtn = $("btn-metareview-confirm");
  if (confirmBtn) confirmBtn.addEventListener("click", confirmSave);
  const plain = $("btn-metareview-plain");
  if (plain) plain.addEventListener("click", saveWithoutChanges);
  const noAsk = $("btn-metareview-noask");
  if (noAsk) noAsk.addEventListener("click", toggleNoAsk);
  const body = $("metareview-body");
  if (body) {
    body.addEventListener("input", (e) => {
      const key = e.target && e.target.dataset ? e.target.dataset.metareviewInput : "";
      if (!key) return;
      const box = document.querySelector(`[data-metareview-err="${key}"]`);
      if (box && !box.classList.contains("hidden")) {
        box.classList.add("hidden");
        e.target.setAttribute("aria-invalid", "false");
      }
      syncUndo();
    });
    body.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-metareview-undo]");
      if (!btn) return;
      const key = btn.dataset.metareviewUndo;
      const el = $(inputId(key));
      if (el) {
        el.value = currentOf(key);
        el.focus();
      }
      syncUndo();
    });
    body.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && e.target && e.target.dataset && e.target.dataset.metareviewInput) {
        e.preventDefault();
        confirmSave();
      }
    });
  }
}
