/* Модуль metafix.js — окно «Исправить названия»: поиск книг с названием из имени файла или без автора,
   предложения (очистка имени и/или ИИ), применение выбранных и откат. Данные хранятся на сервере;
   сюда приходят только id книг и показываемый текст. */
"use strict";

import { $ } from "./state.js";
import { api } from "./api.js";
import { escapeHtml, pluralRu } from "./utils.js";

const POLL_MS = 700;

const view = {
  scan: null,
  checked: new Set(),
  timer: 0,
  applying: false,
  hooks: { toast: () => {}, onLibrary: () => {} },
};

function confidenceText(r) {
  const p = r.proposal || {};
  if (p.method !== "ai") return "по имени файла";
  const c = Number(p.confidence || 0);
  if (c >= 0.8) return "ИИ · уверенно";
  if (c >= 0.6) return "ИИ · вероятно";
  return "ИИ · неточно";
}

function authorText(a) {
  const s = String(a || "").trim();
  return s || "без автора";
}

function seriesText(p) {
  if (!p.series) return "";
  return p.series_no ? `${p.series} · №${p.series_no}` : p.series;
}

function rowHtml(r) {
  const p = r.proposal || {};
  const was = `<div class="metafix-was"><span class="metafix-title">${escapeHtml(r.title || "Без названия")}</span>`
    + `<span class="metafix-author">${escapeHtml(authorText(r.author))}</span></div>`;
  const authorChanged = p.author && p.author !== r.author;
  const seriesLine = seriesText(p);
  const will = `<div class="metafix-will"><span class="metafix-title">${escapeHtml(p.title || r.title)}</span>`
    + `<span class="metafix-author${authorChanged ? " is-new" : ""}">${escapeHtml(authorText(authorChanged ? p.author : r.author))}</span>`
    + (seriesLine ? `<span class="metafix-series">${escapeHtml(seriesLine)}</span>` : "")
    + `</div>`;
  const checked = view.checked.has(r.id) ? " checked" : "";
  return `<label class="metafix-row" data-metafix-id="${escapeHtml(r.id)}">
    <input type="checkbox" class="metafix-check" data-metafix-check="${escapeHtml(r.id)}"${checked}>
    ${was}
    <span class="metafix-arrow" aria-hidden="true"><svg class="ic ic-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14"/><path d="m12 5 7 7-7 7"/></svg></span>
    ${will}
    <span class="metafix-conf${r.auto ? "" : " is-weak"}" title="${escapeHtml((p.notes || []).join("; "))}">${escapeHtml(confidenceText(r))}</span>
  </label>`;
}

function render() {
  const s = view.scan || { running: true, done: 0, total: 0, results: [] };
  const results = s.results || [];
  const body = $("metafix-body");
  const sub = $("metafix-subtitle");
  const note = $("metafix-note");
  if (!body) return;

  if (s.running) {
    sub.textContent = s.total ? `Проверено ${s.done} из ${s.total}` : "Ищу книги для проверки…";
  } else if (results.length) {
    sub.textContent = `Найдено ${results.length} ${pluralRu(results.length, "предложение", "предложения", "предложений")}`;
  } else {
    sub.textContent = "";
  }

  const notes = [];
  if (!s.running || results.length) {
    if (!s.ai_used) notes.push("ИИ не настроен: предлагаются только очистки имён файлов, автора определить нельзя.");
    else if (s.model) notes.push(`Проверка с моделью ${s.model}. Название и автор принимаются, только если подтверждаются текстом книги или именем файла.`);
    notes.push(s.write_to_file
      ? "Название, автор и серия будут записаны в готовый FB2; исходный файл сохранится в копии."
      : "Меняется только показ в библиотеке, файлы книг не изменяются. Запись в файл включается в настройках.");
  }
  note.innerHTML = notes.map((t) => `<p>${escapeHtml(t)}</p>`).join("");
  note.classList.toggle("hidden", !notes.length);

  if (!results.length) {
    body.innerHTML = s.running
      ? '<div class="metafix-empty"><span class="metafix-spinner" aria-hidden="true"></span><span>Читаю начало книг и сверяю данные…</span></div>'
      : `<div class="metafix-empty">${s.error ? "Проверка прервана. Попробуйте ещё раз позже." : "Все названия и авторы выглядят нормально, исправлять нечего."}</div>`;
  } else {
    body.innerHTML = results.map(rowHtml).join("");
  }
  syncFooter();
}

function syncFooter() {
  const s = view.scan || {};
  const results = s.results || [];
  const n = results.filter((r) => view.checked.has(r.id)).length;
  const btn = $("btn-metafix-apply");
  btn.disabled = !n || view.applying;
  btn.textContent = n ? `Применить выбранные (${n})` : "Применить";
  const all = $("metafix-select-all");
  all.disabled = !results.length;
  all.checked = Boolean(results.length) && n === results.length;
  all.indeterminate = n > 0 && n < results.length;
  const weak = results.filter((r) => !r.auto).length;
  $("metafix-foot-info").textContent = weak ? `Без отметки по умолчанию: ${weak} — проверьте вручную` : "";
}

function applyScan(snap) {
  const prevIds = new Set(((view.scan && view.scan.results) || []).map((r) => r.id));
  view.scan = snap;
  for (const r of snap.results || []) {
    // Новые строки: заранее отмечены только уверенные
    if (!prevIds.has(r.id) && r.auto) view.checked.add(r.id);
  }
  const alive = new Set((snap.results || []).map((r) => r.id));
  for (const id of Array.from(view.checked)) if (!alive.has(id)) view.checked.delete(id);
}

async function poll() {
  view.timer = 0;
  if (!isMetaFixOpen()) return;
  const res = await api().get_metadata_scan();
  if (!isMetaFixOpen()) return;
  if (res && res.ok) {
    applyScan(res);
    render();
    if (res.running) view.timer = setTimeout(poll, POLL_MS);
  }
}

export function isMetaFixOpen() {
  const m = $("modal-metafix");
  return Boolean(m && !m.classList.contains("hidden"));
}

export async function openMetaFixModal() {
  if (!api() || !api().start_metadata_scan) return;
  view.checked = new Set();
  view.scan = { running: true, done: 0, total: 0, results: [] };
  $("modal-metafix").classList.remove("hidden");
  render();
  const res = await api().start_metadata_scan(null);
  if (res && res.ok) applyScan(res);
  render();
  if (view.scan && view.scan.running) {
    clearTimeout(view.timer);
    view.timer = setTimeout(poll, POLL_MS);
  }
}

export function closeMetaFixModal() {
  const m = $("modal-metafix");
  if (m) m.classList.add("hidden");
  clearTimeout(view.timer);
  view.timer = 0;
}

async function applySelected() {
  const ids = Array.from(view.checked);
  if (!ids.length || view.applying) return;
  view.applying = true;
  syncFooter();
  try {
    const res = await api().apply_metadata_fixes(ids);
    if (res && res.ok) {
      if (Array.isArray(res.library)) view.hooks.onLibrary(res.library);
      const done = Number(res.applied_count || 0);
      const notes = (res.applied || []).map((a) => a.message).filter(Boolean);
      view.hooks.toast(
        done ? `Исправлено: ${done}. Вернуть можно в меню книги.` : "Ничего не изменено",
        done ? "ok" : "warn"
      );
      if (notes.length) view.hooks.toast(notes[0], "warn");
      const snap = await api().get_metadata_scan();
      if (snap && snap.ok) applyScan(snap);
      render();
      if (!((view.scan && view.scan.results) || []).length && !(view.scan && view.scan.running)) closeMetaFixModal();
    } else {
      view.hooks.toast("Не удалось применить исправления", "warn");
    }
  } finally {
    view.applying = false;
    if (isMetaFixOpen()) syncFooter();
  }
}

export async function revertMetaFix(entryId) {
  const res = await api().revert_metadata_fix(entryId);
  if (res && res.ok) {
    if (Array.isArray(res.library)) view.hooks.onLibrary(res.library);
    view.hooks.toast(res.message ? `Показ возвращён. ${res.message}` : "Исходные название и автор возвращены", res.message ? "warn" : "ok");
  } else {
    view.hooks.toast((res && res.message) || "Не удалось вернуть исходные данные", "warn");
  }
}

export function initMetaFixUi(hooks) {
  view.hooks = { ...view.hooks, ...(hooks || {}) };
  const open = $("btn-lib-fix-meta");
  if (open) open.addEventListener("click", () => openMetaFixModal());
  const close = $("btn-close-metafix");
  if (close) close.addEventListener("click", closeMetaFixModal);
  const modal = $("modal-metafix");
  if (modal) {
    modal.addEventListener("click", (e) => {
      if (e.target === modal) closeMetaFixModal();
    });
  }
  const body = $("metafix-body");
  if (body) {
    body.addEventListener("change", (e) => {
      const cb = e.target.closest("[data-metafix-check]");
      if (!cb) return;
      const id = cb.dataset.metafixCheck;
      if (cb.checked) view.checked.add(id);
      else view.checked.delete(id);
      syncFooter();
    });
  }
  const all = $("metafix-select-all");
  if (all) {
    all.addEventListener("change", () => {
      const results = (view.scan && view.scan.results) || [];
      view.checked = all.checked ? new Set(results.map((r) => r.id)) : new Set();
      render();
    });
  }
  const apply = $("btn-metafix-apply");
  if (apply) apply.addEventListener("click", applySelected);
}

// Число книг, которым предлагается проверка (для счётчика на кнопке в шапке библиотеки)
export function countSuspectBooks(items) {
  return (items || []).filter((e) => e && e.metadata_suspect).length;
}

export function entryHasMetaFix(entry) {
  return Boolean(entry && entry.metadata_fix && entry.metadata_fix.state === "applied");
}
