/* Модуль formats.js — формат готовых книг (FB2 / EPUB / AZW3): список, переключатели, меню выбора. */
"use strict";

import { $, state } from "./state.js";
import { icon } from "./icons.js";
import { escapeHtml } from "./utils.js";
import { getLang, t } from "./i18n.js";

const FALLBACK = { id: "fb2", label: "FB2", ext: ".fb2", hint: "" };

/** Форматы, которые умеет записывать эта сборка (приходят с сервера). */
export function availableFormats() {
  const list = Array.isArray(state.outputFormats) ? state.outputFormats.filter((f) => f && f.id) : [];
  return list.length ? list : [FALLBACK];
}

export function formatInfo(id) {
  const key = String(id || "").toLowerCase();
  return availableFormats().find((f) => f.id === key)
    || (key ? { id: key, label: key.toUpperCase(), ext: `.${key}`, hint: "" } : FALLBACK);
}

export function formatLabel(id) {
  return formatInfo(id).label;
}

/** Формат по умолчанию из настроек; недоступный (например, AZW3 до его появления) — FB2. */
export function defaultFormat() {
  const id = String((state.settings && state.settings.output_format) || "fb2").toLowerCase();
  return availableFormats().some((f) => f.id === id) ? id : "fb2";
}

/** Формат, в котором книга очереди будет собрана (или уже собрана). */
export function itemFormat(item) {
  if (!item) return defaultFormat();
  if (item.status === "done" && item.out_format) return String(item.out_format).toLowerCase();
  const choice = String(item.output_format || "").toLowerCase();
  if (choice && availableFormats().some((f) => f.id === choice)) return choice;
  // EPUB в очереди по умолчанию остаётся EPUB (нативный режим решает сервер и присылает pipeline_mode)
  if (item.pipeline_mode === "native_epub") return "epub";
  return defaultFormat();
}

/** Суффикс файла «рядом с оригиналом»: _fixed.epub. */
export function sidecarSuffix(fmt = defaultFormat()) {
  return `_fixed${formatInfo(fmt).ext}`;
}

/** Расширение результата книги библиотеки: по формату результата, иначе по исходнику. */
export function entryFormatLabel(entry) {
  if (!entry) return "";
  const id = String(entry.out_format || "").toLowerCase();
  return id ? formatLabel(id) : String(entry.ext || "").toUpperCase();
}

function paintSegment(root, current, attr) {
  const ids = Array.from(root.querySelectorAll(`[${attr}]`));
  let idx = -1;
  ids.forEach((btn, i) => {
    const active = btn.getAttribute(attr) === current;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-checked", String(active));
    if (active) idx = i;
  });
  root.style.setProperty("--seg-n", String(Math.max(1, ids.length)));
  root.style.setProperty("--seg-i", String(Math.max(0, idx)));
}

function buildSegment(root, formats, attr, btnClass) {
  const sig = `${getLang()}:${formats.map((f) => `${f.id}:${f.hint || ""}`).join(",")}`;
  if (root.dataset.fmtSig === sig) return;
  root.dataset.fmtSig = sig;
  const slider = root.querySelector(".seg-slider");
  root.innerHTML = (slider ? slider.outerHTML : "")
    + formats.map((f) => `<button class="${btnClass}" type="button" role="radio" ${attr}="${escapeHtml(f.id)}" aria-checked="false" title="${escapeHtml(f.hint || f.label)}"><span>${escapeHtml(f.label)}</span></button>`).join("");
}

/** Перерисовывает переключатели формата (боковая панель и «Настройки → Файлы») и подсказку. */
export function renderFormatControls() {
  const formats = availableFormats();
  const cur = defaultFormat();
  const row = $("output-format-row");
  if (row) row.classList.toggle("hidden", formats.length < 2);
  const side = $("output-format-seg");
  if (side) {
    buildSegment(side, formats, "data-out-format", "pr-seg-btn");
    paintSegment(side, cur, "data-out-format");
  }
  const grp = $("output-format-group");
  if (grp) {
    buildSegment(grp, formats, "data-out-format", "save-seg-btn");
    paintSegment(grp, cur, "data-out-format");
  }
  const hint = $("output-format-hint");
  if (hint) {
    const info = formatInfo(cur);
    hint.textContent = cur === "fb2"
      ? t("set.outputFormatHintFb2")
      : t("set.outputFormatHintExport", { label: info.label, hint: info.hint || info.label });
  }
}

/** Вешает обработчики кликов по переключателям; onChange(id) вызывается после смены формата. */
export function bindFormatControls(onChange) {
  const handler = (ev) => {
    const btn = ev.target.closest("[data-out-format]");
    if (!btn || btn.disabled) return;
    onChange(btn.getAttribute("data-out-format"));
  };
  ["output-format-seg", "output-format-group"].forEach((id) => {
    const el = $(id);
    if (el) el.addEventListener("click", handler);
  });
}

// ---- Маленькое меню выбора формата (в стиле меню книги библиотеки) ----
let menuEl = null;
let menuAnchor = null;

export function closeFormatMenu() {
  if (!menuEl) return;
  const el = menuEl;
  menuEl = null;
  if (menuAnchor) menuAnchor.setAttribute("aria-expanded", "false");
  menuAnchor = null;
  el.classList.remove("is-open");
  setTimeout(() => el.remove(), 140);
  document.removeEventListener("mousedown", onOutside, true);
  document.removeEventListener("keydown", onKey, true);
}

function onOutside(ev) {
  if (menuEl && !menuEl.contains(ev.target) && !(menuAnchor && menuAnchor.contains(ev.target))) closeFormatMenu();
}

function onKey(ev) {
  if (!menuEl) return;
  if (ev.key === "Escape") {
    ev.preventDefault();
    const anchor = menuAnchor;
    closeFormatMenu();
    if (anchor) anchor.focus({ preventScroll: true });
    return;
  }
  if (ev.key === "Tab") {
    closeFormatMenu();
    return;
  }
  if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp" && ev.key !== "Home" && ev.key !== "End") return;
  const items = Array.from(menuEl.querySelectorAll(".lib-menu-item:not(:disabled)"));
  if (!items.length) return;
  ev.preventDefault();
  const idx = items.indexOf(document.activeElement);
  let next = 0;
  if (ev.key === "ArrowDown") next = idx < 0 ? 0 : (idx + 1) % items.length;
  else if (ev.key === "ArrowUp") next = idx < 0 ? items.length - 1 : (idx - 1 + items.length) % items.length;
  else if (ev.key === "End") next = items.length - 1;
  items[next].focus({ preventScroll: true });
}

/**
 * Показывает меню у кнопки. items — [{id, label, hint, current, disabled}], id "" — «как в настройках».
 * onPick(id) вызывается после выбора. Повторный клик по той же кнопке закрывает меню.
 */
export function openFormatMenu(anchorEl, items, onPick, title = "") {
  const reopenSame = menuEl && menuAnchor === anchorEl;
  closeFormatMenu();
  if (reopenSame || !anchorEl) return;
  const menu = document.createElement("div");
  menu.className = "lib-menu";
  menu.setAttribute("role", "menu");
  menu.innerHTML = (title ? `<div class="lib-menu-info" role="presentation">${escapeHtml(title)}</div>` : "")
    + items.map((it) => `<button class="lib-menu-item" type="button" role="menuitemradio" aria-checked="${it.current ? "true" : "false"}" data-fmt-pick="${escapeHtml(it.id)}"${it.disabled ? " disabled" : ""}${it.hint ? ` title="${escapeHtml(it.hint)}"` : ""}><span>${escapeHtml(it.label)}</span>${it.current ? icon("check", "sm", "lib-menu-check") : ""}</button>`).join("");
  document.body.appendChild(menu);
  const rect = menu.getBoundingClientRect();
  const a = anchorEl.getBoundingClientRect();
  const x = Math.max(8, Math.min(a.left, window.innerWidth - rect.width - 8));
  let y = a.bottom + 4;
  if (y + rect.height > window.innerHeight - 8) y = Math.max(8, a.top - rect.height - 4);
  menu.style.left = `${x}px`;
  menu.style.top = `${y}px`;
  menu.style.transformOrigin = `${Math.round(a.left + a.width / 2 - x)}px ${y >= a.bottom ? "0" : "100%"}`;
  menuEl = menu;
  menuAnchor = anchorEl;
  anchorEl.setAttribute("aria-expanded", "true");
  requestAnimationFrame(() => menu.classList.add("is-open"));
  const first = menu.querySelector('.lib-menu-item:not(:disabled)[aria-checked="true"]')
    || menu.querySelector(".lib-menu-item:not(:disabled)");
  if (first) first.focus({ preventScroll: true });
  document.addEventListener("mousedown", onOutside, true);
  document.addEventListener("keydown", onKey, true);
  menu.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-fmt-pick]");
    if (!btn || btn.disabled) return;
    const id = btn.getAttribute("data-fmt-pick");
    closeFormatMenu();
    onPick(id);
  });
}

/** Пункты меню выбора формата: «Как в настройках» + доступные форматы. */
export function formatMenuItems(choice, { withDefault = true, itemDefault = "" } = {}) {
  const items = [];
  if (withDefault) {
    // itemDefault — фактический формат книги без ручного выбора (нативный EPUB остаётся EPUB,
    // даже если в очереди выбран FB2): меню показывает то же, что подпись в строке.
    const eff = itemDefault || defaultFormat();
    const label = eff === defaultFormat()
      ? t("sidebar.formatAsSettings", { fmt: formatLabel(eff) })
      : t("sidebar.formatAsSource", { fmt: formatLabel(eff) });
    items.push({ id: "", label, current: !choice });
  }
  availableFormats().forEach((f) => items.push({ id: f.id, label: f.label, hint: f.hint, current: choice === f.id }));
  return items;
}
