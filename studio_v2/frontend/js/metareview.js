/* Модуль metareview.js — окно «Данные книги» перед сохранением (этап F).
   Открывается ТОЛЬКО из кнопки «Сохранить» конкретной книги (см. saveCurrent в main.js), никогда сам.
   Предложение хранится на сервере; сюда приходят показываемые значения и token, обратно уходят
   только значения, которые ввёл пользователь (четыре поля). */
"use strict";

import { $ } from "./state.js";
import { api } from "./api.js";
import { escapeHtml } from "./utils.js";

const MAX_LEN = 300;
const MAX_NO = 9999;

const FIELDS = [
  { key: "title", label: "Название", placeholder: "Название книги" },
  { key: "author", label: "Автор", placeholder: "Имя Фамилия" },
  { key: "series", label: "Серия", placeholder: "Без серии" },
  { key: "series_no", label: "Номер в серии", placeholder: "—", numeric: true },
];

const SOURCE_TEXT = {
  text: "по тексту книги",
  filename: "по имени файла",
  clean: "очистка имени файла",
  ai: "предложено ИИ",
  library: "по библиотеке",
};

const view = {
  itemId: "",
  data: null,
  saveMode: "",
  resolve: null,
  busy: false,
  noAsk: false,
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
  if (f.changed && f.source) parts.push(`Предложено: ${SOURCE_TEXT[f.source] || f.source}`);
  if (f.current_source === "pipeline_ai") parts.push("сейчас заполнено ИИ при обработке, не проверено");
  return parts.join(" · ");
}

function rowHtml(def) {
  const f = (view.data && view.data.fields && view.data.fields[def.key]) || {};
  const cur = asText(f.current);
  const val = asText(f.proposed !== undefined ? f.proposed : f.current);
  const curText = cur || (def.key === "author" ? "без автора" : "пусто");
  const note = sourceNote(f);
  const id = inputId(def.key);
  return `<div class="metareview-row${f.changed ? " is-proposed" : ""}" data-metareview-key="${def.key}">
    <label class="metareview-label" for="${id}">${escapeHtml(def.label)}</label>
    <div class="metareview-field">
      <div class="metareview-input-line">
        <input id="${id}" class="input metareview-input${def.numeric ? " is-numeric" : ""}" type="text"
          ${def.numeric ? 'inputmode="numeric" autocomplete="off"' : 'autocomplete="off"'}
          maxlength="${def.numeric ? 4 : MAX_LEN + 20}" spellcheck="false"
          placeholder="${escapeHtml(def.placeholder)}" value="${escapeHtml(val)}" data-metareview-input="${def.key}">
        <button class="btn btn-ghost btn-xs metareview-undo hidden" type="button" data-metareview-undo="${def.key}" title="Вернуть значение, которое сейчас в книге">Как было</button>
      </div>
      <div class="metareview-meta">
        <span class="metareview-current">Сейчас: ${escapeHtml(curText)}</span>
        ${note ? `<span class="metareview-source">${escapeHtml(note)}</span>` : ""}
      </div>
      <div class="metareview-err hidden" data-metareview-err="${def.key}" role="alert"></div>
    </div>
  </div>`;
}

function readValues() {
  const out = {};
  for (const def of FIELDS) {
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
  if (!title) errors.title = "Название не может быть пустым";
  for (const k of ["title", "author", "series"]) {
    if (clean(v[k]).length > MAX_LEN) errors[k] = `Не длиннее ${MAX_LEN} символов`;
  }
  if (author && author !== clean(currentOf("author")) && author.split(" ").length < 2 && !errors.author) {
    errors.author = "Укажите имя и фамилию через пробел";
  }
  const no = String(v.series_no || "").trim();
  if (no) {
    if (!/^\d+$/.test(no) || Number(no) < 1 || Number(no) > MAX_NO) {
      errors.series_no = "Номер — целое число от 1 до 9999";
    } else if (!series) {
      errors.series_no = "Номер указывается только вместе с серией";
    }
  }
  return errors;
}

function showErrors(errors) {
  for (const def of FIELDS) {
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
  for (const def of FIELDS) {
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
  if (c) c.textContent = busy ? "Сохраняю…" : "Подтвердить и сохранить";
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
    link.textContent = view.noAsk ? "Снова спрашивать при сохранении" : "Не спрашивать при сохранении";
    link.setAttribute("aria-pressed", String(view.noAsk));
  }
}

function render() {
  const d = view.data || {};
  const body = $("metareview-body");
  if (!body) return;
  body.innerHTML = FIELDS.map(rowHtml).join("");
  const sub = $("metareview-sub");
  if (sub) {
    sub.textContent = d.reason === "suspect" || d.reason === "pipeline_ai"
      ? "Проверьте название и автора: они похожи на имя файла или не подтверждены"
      : "Проверьте предложенные данные перед записью файла";
  }
  const notes = [];
  const fileName = d.target && d.target.file_name ? `«${d.target.file_name}»` : "книги";
  notes.push(`Название, автор и серия будут записаны в файл ${fileName}; текст книги и картинки не меняются. Вернуть исходные данные можно в меню книги в библиотеке.`);
  if (d.ai && d.ai.used && d.ai.failed) notes.push("ИИ не ответил — предложение составлено по имени файла.");
  else if (d.ai && d.ai.used) notes.push("Значения ИИ приняты, только если подтверждаются текстом книги или именем файла.");
  for (const n of d.notes || []) notes.push(String(n));
  const note = $("metareview-note");
  if (note) note.innerHTML = notes.map((t) => `<p>${escapeHtml(t)}</p>`).join("");
  showErrors({});
  setFootError("");
  syncUndo();
  syncNoAsk();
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
  view.saveMode = (opts && opts.saveMode) || "";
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
    const firstKey = FIELDS.find((f) => errors[f.key]);
    if (firstKey && $(inputId(firstKey.key))) $(inputId(firstKey.key)).focus();
    return;
  }
  setFootError("");
  setBusy(true);
  let res = null;
  try {
    res = await api().confirm_metadata_and_save(view.itemId, view.data.token, {
      title: values.title,
      author: values.author,
      series: values.series,
      series_no: values.series_no === "" ? null : Number(values.series_no),
    }, view.saveMode);
  } catch (_e) {
    res = null;
  }
  setBusy(false);
  if (res && res.ok) {
    finish({ action: "confirmed", res });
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
  setFootError((res && res.message) || "Не удалось сохранить книгу");
}

function saveWithoutChanges() {
  if (view.busy || !view.data) return;
  finish({ action: "plain", token: String(view.data.token || "") });
}

async function toggleNoAsk() {
  if (!api() || !api().save_settings) return;
  const next = !view.noAsk;
  const res = await api().save_settings({ metadata_review_on_save: next ? "off" : "ask" });
  if (res && res.ok) {
    view.noAsk = next;
    syncNoAsk();
    view.hooks.onSettings(res.settings);
    view.hooks.toast(
      next ? "Окно больше не появится при сохранении. Включить снова можно в настройках." : "Окно снова будет появляться при сохранении",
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
