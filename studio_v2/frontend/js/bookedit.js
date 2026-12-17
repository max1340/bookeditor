/* Модуль bookedit.js — ручная правка данных книги из меню карточки в библиотеке.
   Отдельное окно: не «Данные книги» перед сохранением (metareview.js) и не «Исправить названия».
   Четыре поля: название, автор, серия, номер в серии. Сохранение — через сервер
   (edit_library_book_metadata): запись в библиотеку, в файл — по настройке, откат — как у исправлений. */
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

const view = {
  entryId: "",
  current: null,
  busy: false,
  hooks: { toast: () => {}, onLibrary: () => {}, writeToFile: () => false },
};

function asText(v) {
  return v === null || v === undefined ? "" : String(v);
}

function inputId(key) {
  return `bookedit-in-${key.replace("_", "-")}`;
}

function currentOf(key) {
  return asText(view.current && view.current[key]);
}

function normalize(s) {
  return String(s || "").replace(/\s+/g, " ").trim();
}

function rowHtml(def) {
  const cur = currentOf(def.key);
  const id = inputId(def.key);
  const curText = cur || (def.key === "author" ? t("mrev.noAuthorVal") : def.key === "series" ? t("bedit.noSeriesVal") : t("mrev.emptyVal"));
  const ph = def.phKey ? t(def.phKey) : "—";
  return `<div class="metareview-row" data-bookedit-key="${def.key}">
    <label class="metareview-label" for="${id}">${escapeHtml(t(def.labelKey))}</label>
    <div class="metareview-field">
      <div class="metareview-input-line">
        <input id="${id}" class="input metareview-input${def.numeric ? " is-numeric" : ""}" type="text"
          ${def.numeric ? 'inputmode="numeric" autocomplete="off"' : 'autocomplete="off"'}
          ${def.key === "author" ? 'list="lib-authors-datalist"' : ""}
          maxlength="${def.numeric ? 4 : MAX_LEN + 20}" spellcheck="false"
          placeholder="${escapeHtml(ph)}" value="${escapeHtml(cur)}" data-bookedit-input="${def.key}">
        <button class="btn btn-ghost btn-xs metareview-undo hidden" type="button" data-bookedit-undo="${def.key}" title="${escapeHtml(t("bedit.undoTitle"))}">${escapeHtml(t("mrev.undoBtn"))}</button>
      </div>
      <div class="metareview-meta"><span class="metareview-current">${escapeHtml(t("mrev.nowPrefix", { val: curText }))}</span></div>
      <div class="metareview-err hidden" data-bookedit-err="${def.key}" role="alert"></div>
    </div>
  </div>`;
}

function readValues() {
  const out = {};
  for (const def of FIELD_KEYS) {
    const el = $(inputId(def.key));
    out[def.key] = el ? el.value : "";
  }
  return out;
}

// Подсказки на месте; окончательная проверка — на сервере (sanitize_user_values)
function localErrors(v) {
  const errors = {};
  const title = normalize(v.title);
  const author = normalize(v.author);
  const series = normalize(v.series);
  if (!title) errors.title = t("mrev.errTitleEmpty");
  for (const k of ["title", "author", "series"]) {
    if (normalize(v[k]).length > MAX_LEN) errors[k] = t("mrev.errTooLong", { max: MAX_LEN });
  }
  if (author && author !== normalize(currentOf("author")) && author.split(" ").length < 2 && !errors.author) {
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
    const box = document.querySelector(`[data-bookedit-err="${def.key}"]`);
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
    const btn = document.querySelector(`[data-bookedit-undo="${def.key}"]`);
    const el = $(inputId(def.key));
    if (!btn || !el) continue;
    btn.classList.toggle("hidden", normalize(el.value) === normalize(currentOf(def.key)));
  }
}

function setBusy(busy) {
  view.busy = busy;
  for (const id of ["btn-bookedit-save", "btn-bookedit-cancel"]) {
    const b = $(id);
    if (b) b.disabled = busy;
  }
  const s = $("btn-bookedit-save");
  if (s) s.textContent = busy ? t("bedit.saving") : t("bedit.save");
}

function setFootError(text) {
  const el = $("bookedit-error");
  if (!el) return;
  el.textContent = text || "";
  el.classList.toggle("hidden", !text);
}

function render() {
  const body = $("bookedit-body");
  if (!body) return;
  body.innerHTML = FIELD_KEYS.map(rowHtml).join("");
  const sub = $("bookedit-sub");
  if (sub) sub.textContent = t("bedit.sub");
  const note = $("bookedit-note");
  if (note) {
    const toFile = Boolean(view.hooks.writeToFile());
    note.innerHTML = `<p>${escapeHtml(toFile ? t("bedit.noteFile") : t("bedit.noteLib"))}</p>`;
  }
  showErrors({});
  setFootError("");
  syncUndo();
}

export function rerenderBookEditIfOpen() {
  if (isBookEditOpen() && view.current) render();
}

export function isBookEditOpen() {
  const m = $("modal-bookedit");
  return Boolean(m && !m.classList.contains("hidden"));
}

export function closeBookEdit() {
  if (!isBookEditOpen() || view.busy) return;
  const m = $("modal-bookedit");
  if (m) m.classList.add("hidden");
  view.entryId = "";
  view.current = null;
}

/** Открывает окно для записи библиотеки {id, title, author, series, series_no}. */
export function openBookEdit(entry) {
  if (!entry || !entry.id) return;
  view.entryId = String(entry.id);
  view.current = {
    title: asText(entry.title),
    author: asText(entry.author),
    series: asText(entry.series),
    series_no: asText(entry.series_no),
  };
  setBusy(false);
  render();
  const m = $("modal-bookedit");
  if (m) m.classList.remove("hidden");
  const first = $(inputId("title"));
  if (first) {
    setTimeout(() => {
      first.focus();
      first.select();
    }, 0);
  }
}

async function save() {
  if (view.busy || !view.entryId) return;
  const values = readValues();
  const errors = localErrors(values);
  showErrors(errors);
  const bad = FIELD_KEYS.find((f) => errors[f.key]);
  if (bad) {
    const el = $(inputId(bad.key));
    if (el) el.focus();
    return;
  }
  setFootError("");
  setBusy(true);
  let res = null;
  try {
    res = await api().edit_library_book_metadata(view.entryId, {
      title: values.title,
      author: values.author,
      series: values.series,
      series_no: String(values.series_no || "").trim() === "" ? null : Number(values.series_no),
    });
  } catch (_e) {
    res = null;
  }
  setBusy(false);
  if (res && res.ok) {
    const lib = res.library;
    closeBookEdit();
    if (Array.isArray(lib)) view.hooks.onLibrary(lib);
    if (res.changed === false) {
      view.hooks.toast(res.message || t("bedit.unchangedToast"), "info");
    } else {
      view.hooks.toast(res.message ? `${t("bedit.savedToast")}. ${res.message}` : t("bedit.savedToast"), res.message ? "info" : "ok");
    }
    return;
  }
  if (res && res.code === "invalid_values") {
    showErrors(res.errors || {});
    return;
  }
  setFootError((res && res.message) || t("bedit.saveFail"));
}

export function initBookEditUi(hooks) {
  view.hooks = { ...view.hooks, ...(hooks || {}) };
  const modal = $("modal-bookedit");
  if (!modal) return;
  modal.addEventListener("click", (e) => {
    if (e.target === modal) closeBookEdit();
  });
  const close = $("btn-close-bookedit");
  if (close) close.addEventListener("click", closeBookEdit);
  const cancel = $("btn-bookedit-cancel");
  if (cancel) cancel.addEventListener("click", closeBookEdit);
  const saveBtn = $("btn-bookedit-save");
  if (saveBtn) saveBtn.addEventListener("click", save);
  const body = $("bookedit-body");
  if (!body) return;
  body.addEventListener("input", (e) => {
    const key = e.target && e.target.dataset ? e.target.dataset.bookeditInput : "";
    if (!key) return;
    const box = document.querySelector(`[data-bookedit-err="${key}"]`);
    if (box && !box.classList.contains("hidden")) {
      box.classList.add("hidden");
      e.target.setAttribute("aria-invalid", "false");
    }
    syncUndo();
  });
  body.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-bookedit-undo]");
    if (!btn) return;
    const key = btn.dataset.bookeditUndo;
    const el = $(inputId(key));
    if (el) {
      el.value = currentOf(key);
      el.focus();
    }
    syncUndo();
  });
  body.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target && e.target.dataset && e.target.dataset.bookeditInput) {
      e.preventDefault();
      save();
    }
  });
}
