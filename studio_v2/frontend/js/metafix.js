/* Модуль metafix.js — окно «Исправить названия»: поиск книг с названием из имени файла или без автора,
   предложения (очистка имени и/или ИИ), применение выбранных и откат. Данные хранятся на сервере;
   сюда приходят только id книг и показываемый текст. */
"use strict";

import { $, state } from "./state.js";
import { api } from "./api.js";
import { icon } from "./icons.js";
import { escapeHtml, pluralRu } from "./utils.js";

const POLL_MS = 700;

const SOURCE_LABELS = {
  web: "из каталога",
  library: "из серии в библиотеке",
  text: "из текста книги",
  filename: "из имени файла",
  clean: "очистка имени",
  ai: "ИИ",
};

const view = {
  scan: null,
  checked: new Set(),
  edits: new Map(),
  editingId: null,
  wizardMode: false,
  timer: 0,
  applying: false,
  hooks: { toast: () => {}, onLibrary: () => {}, onOpenAuthors: () => {} },
};

function confidenceText(r) {
  const p = r.proposal || {};
  if (p.method !== "ai") return "по имени файла";
  const c = Number(p.confidence || 0);
  if (c >= 0.8) return "ИИ · уверенно";
  if (c >= 0.6) return "ИИ · вероятно";
  return "ИИ · неточно";
}

function sourceBadgeText(r) {
  const p = r.proposal || {};
  const srcs = p.sources || {};
  const aSrc = String(srcs.author || "").trim();
  const tSrc = String(srcs.title || "").trim();
  if (aSrc === "web" || aSrc === "library") {
    return `автор: ${SOURCE_LABELS[aSrc]}`;
  }
  const primary = tSrc || aSrc;
  if (primary && SOURCE_LABELS[primary]) {
    return SOURCE_LABELS[primary];
  }
  const notes = Array.isArray(p.notes) ? p.notes : [];
  return notes.length ? String(notes[0] || "") : "";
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
  const edited = view.edits.get(r.id);
  const propTitle = edited ? edited.title : (p.title || r.title);
  const propAuthor = edited ? edited.author : (p.author || r.author);
  const was = `<div class="metafix-was"><span class="metafix-title">${escapeHtml(r.title || "Без названия")}</span>`
    + `<span class="metafix-author">${escapeHtml(authorText(r.author))}</span></div>`;
  const authorChanged = propAuthor && propAuthor !== r.author;
  const seriesLine = seriesText(p);
  let will;
  if (view.editingId === r.id) {
    will = `<div class="metafix-will metafix-inline-edit" data-metafix-editor="${escapeHtml(r.id)}">`
      + `<input type="text" class="input input-xs metafix-inline-input" data-metafix-field="title" value="${escapeHtml(propTitle)}" placeholder="Название">`
      + `<div class="metafix-inline-row">`
      + `<input type="text" class="input input-xs metafix-inline-input" data-metafix-field="author" value="${escapeHtml(propAuthor || "")}" placeholder="Автор">`
      + `<button type="button" class="btn btn-primary btn-xs" data-metafix-edit-save="${escapeHtml(r.id)}" title="Сохранить правку" aria-label="Сохранить правку">${icon("check", "xs")}</button>`
      + `<button type="button" class="btn btn-ghost btn-xs" data-metafix-edit-cancel="${escapeHtml(r.id)}" title="Отмена" aria-label="Отмена">${icon("close", "xs")}</button>`
      + `</div></div>`;
  } else {
    will = `<div class="metafix-will">`
      + `<div class="metafix-will-head"><span class="metafix-title">${escapeHtml(propTitle)}</span>`
      + `<button type="button" class="btn-icon btn-xs metafix-edit-btn" data-metafix-edit="${escapeHtml(r.id)}" title="Подправить вручную" aria-label="Подправить вручную">${icon("pencil", "xs")}</button></div>`
      + `<span class="metafix-author${authorChanged ? " is-new" : ""}">${escapeHtml(authorText(authorChanged ? propAuthor : (propAuthor || r.author)))}</span>`
      + (seriesLine ? `<span class="metafix-series">${escapeHtml(seriesLine)}</span>` : "")
      + `</div>`;
  }
  const srcText = sourceBadgeText(r);
  const checked = view.checked.has(r.id) ? " checked" : "";
  return `<div class="metafix-row" data-metafix-id="${escapeHtml(r.id)}">
    <input type="checkbox" class="metafix-check" data-metafix-check="${escapeHtml(r.id)}"${checked}>
    ${was}
    <span class="metafix-arrow" aria-hidden="true">${icon("chevron-right", "sm")}</span>
    ${will}
    <div class="metafix-meta-col">
      <span class="metafix-conf${r.auto ? "" : " is-weak"}" title="${escapeHtml((p.notes || []).join("; "))}">${escapeHtml(confidenceText(r))}</span>
      ${srcText ? `<span class="metafix-source">${escapeHtml(srcText)}</span>` : ""}
    </div>
  </div>`;
}

function render() {
  const s = view.scan || { running: true, done: 0, total: 0, results: [] };
  const results = s.results || [];
  const body = $("metafix-body");
  const sub = $("metafix-subtitle");
  const note = $("metafix-note");
  if (!body) return;

  let subText = "";
  if (s.running) {
    subText = s.total ? `Проверено ${s.done} из ${s.total}` : "Ищу книги для проверки…";
  } else if (results.length) {
    subText = `Найдено ${results.length} ${pluralRu(results.length, "предложение", "предложения", "предложений")}`;
  }
  if (subText && view.wizardMode && Number(state.authorSuggestions || 0) > 0) {
    subText = `Шаг 1 из 2 · ${subText}`;
  }
  sub.textContent = subText;

  const notes = [];
  if (!s.running || results.length) {
    if (!s.ai_used) notes.push("ИИ не настроен: предлагаются только очистки имён файлов, автора определить нельзя.");
    else if (s.model) notes.push(`Проверка с моделью ${s.model}. Названия и авторы сверяются с текстом книги, серией в библиотеке и каталогами.`);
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
  const nextAuth = $("btn-metafix-next-authors");
  if (nextAuth) {
    const dupN = Number(state.authorSuggestions || 0);
    nextAuth.classList.toggle("hidden", Boolean(s.running) || dupN <= 0);
    const lbl = nextAuth.querySelector("[data-metafix-next-label]");
    if (lbl) lbl.textContent = dupN > 0 ? `Объединить похожих авторов (${dupN})` : "Объединить похожих авторов";
  }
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

export async function openMetaFixModal(opts = {}) {
  if (!api() || !api().start_metadata_scan) return;
  view.checked = new Set();
  view.edits = new Map();
  view.editingId = null;
  view.wizardMode = Boolean(opts && opts.wizard);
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
  view.editingId = null;
  view.wizardMode = false;
  clearTimeout(view.timer);
  view.timer = 0;
}

async function applySelected() {
  const ids = Array.from(view.checked);
  if (!ids.length || view.applying) return;
  view.applying = true;
  syncFooter();
  try {
    const overrides = {};
    for (const id of ids) {
      const ov = view.edits.get(id);
      if (ov) overrides[id] = ov;
    }
    const res = await api().apply_metadata_fixes(ids, Object.keys(overrides).length ? overrides : null);
    if (res && res.ok) {
      if (res.author_suggestions != null) state.authorSuggestions = Number(res.author_suggestions || 0);
      if (Array.isArray(res.library)) view.hooks.onLibrary(res.library);
      for (const id of ids) view.edits.delete(id);
      const done = Number(res.applied_count || 0);
      const notes = (res.applied || []).map((a) => a.message).filter(Boolean);
      const dupN = Number(state.authorSuggestions || 0);
      if (view.wizardMode && dupN > 0 && done > 0) {
        view.hooks.toast(`Исправлено: ${done}. Переходим к дублям авторов`, "ok");
      } else {
        view.hooks.toast(
          done ? `Исправлено: ${done}. Вернуть можно в меню книги.` : "Ничего не изменено",
          done ? "ok" : "warn"
        );
      }
      if (notes.length) view.hooks.toast(notes[0], "warn");
      const snap = await api().get_metadata_scan();
      if (snap && snap.ok) applyScan(snap);
      render();
      const left = ((view.scan && view.scan.results) || []).length;
      const running = Boolean(view.scan && view.scan.running);
      if (!left && !running) {
        if (view.wizardMode && dupN > 0) {
          closeMetaFixModal();
          view.hooks.onOpenAuthors({ wizardStep2: true });
        } else if (dupN <= 0) {
          closeMetaFixModal();
        }
      }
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
    const saveInlineEdit = (id) => {
      const editor = body.querySelector(`[data-metafix-editor="${CSS.escape(id)}"]`);
      if (!editor) return;
      const tEl = editor.querySelector('[data-metafix-field="title"]');
      const aEl = editor.querySelector('[data-metafix-field="author"]');
      const title = String((tEl && tEl.value) || "").trim();
      const author = String((aEl && aEl.value) || "").trim();
      if (!title) {
        view.hooks.toast("Название не может быть пустым", "warn");
        return;
      }
      view.edits.set(id, { title, author });
      view.checked.add(id);
      view.editingId = null;
      render();
    };
    body.addEventListener("change", (e) => {
      const cb = e.target.closest("[data-metafix-check]");
      if (!cb) return;
      const id = cb.dataset.metafixCheck;
      if (cb.checked) view.checked.add(id);
      else view.checked.delete(id);
      syncFooter();
    });
    body.addEventListener("click", (e) => {
      const editBtn = e.target.closest("[data-metafix-edit]");
      if (editBtn) {
        e.preventDefault();
        view.editingId = editBtn.dataset.metafixEdit;
        render();
        const inp = body.querySelector(`[data-metafix-editor="${CSS.escape(view.editingId)}"] [data-metafix-field="title"]`);
        if (inp) inp.focus();
        return;
      }
      const saveBtn = e.target.closest("[data-metafix-edit-save]");
      if (saveBtn) {
        e.preventDefault();
        saveInlineEdit(saveBtn.dataset.metafixEditSave);
        return;
      }
      const cancelBtn = e.target.closest("[data-metafix-edit-cancel]");
      if (cancelBtn) {
        e.preventDefault();
        view.editingId = null;
        render();
      }
    });
    body.addEventListener("keydown", (e) => {
      const editor = e.target.closest("[data-metafix-editor]");
      if (!editor) return;
      const id = editor.dataset.metafixEditor;
      if (e.key === "Enter") {
        e.preventDefault();
        saveInlineEdit(id);
      } else if (e.key === "Escape") {
        e.preventDefault();
        view.editingId = null;
        render();
      }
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
  const nextAuth = $("btn-metafix-next-authors");
  if (nextAuth) {
    nextAuth.addEventListener("click", () => {
      const wiz = view.wizardMode;
      closeMetaFixModal();
      view.hooks.onOpenAuthors({ wizardStep2: wiz });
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
