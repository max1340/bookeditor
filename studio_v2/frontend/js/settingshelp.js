/* Модуль settingshelp.js — значок «?» с пояснением к настройкам.
 * Описание остаётся в DOM (для экранного диктора), а на экране показывается плавающей
 * подсказкой при наведении, фокусе или клике. Разметка: <span data-help data-i18n="…">. */
"use strict";

import { t } from "./i18n.js";
import { icon } from "./icons.js";

const CONTAINERS = ".setting-row, .settings-update-toggle, .field-group, .dict-sec";
const TITLES = ".setting-row-title, .field-label, .dict-title";
const HOVER_OPEN_MS = 250;
const HOVER_CLOSE_MS = 100;
const GAP = 6;
const MARGIN = 8;

let seq = 0;
let pop = null;
let current = null; // { btn, pinned }
let openTimer = 0;
let closeTimer = 0;
let hideTimer = 0;
let ready = false;
let openedAt = 0;

function ensurePop() {
  if (pop) return pop;
  pop = document.createElement("div");
  pop.id = "set-help-pop";
  pop.className = "set-help-pop";
  pop.setAttribute("role", "tooltip");
  pop.hidden = true;
  pop.addEventListener("mouseenter", () => window.clearTimeout(closeTimer));
  pop.addEventListener("mouseleave", () => scheduleClose());
  document.body.appendChild(pop);
  return pop;
}

function place(btn) {
  const r = btn.getBoundingClientRect();
  const vw = document.documentElement.clientWidth;
  const vh = document.documentElement.clientHeight;
  pop.style.left = "0px";
  pop.style.top = "0px";
  const pw = pop.offsetWidth;
  const ph = pop.offsetHeight;
  let left = Math.min(Math.max(MARGIN, r.left), Math.max(MARGIN, vw - pw - MARGIN));
  let top = r.bottom + GAP;
  if (top + ph > vh - MARGIN) top = Math.max(MARGIN, r.top - GAP - ph);
  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(top)}px`;
}

function openFor(btn, pinned) {
  window.clearTimeout(openTimer);
  window.clearTimeout(closeTimer);
  window.clearTimeout(hideTimer);
  if (current && current.btn !== btn) current.btn.setAttribute("aria-expanded", "false");
  const desc = document.getElementById(btn.getAttribute("aria-describedby") || "");
  const text = desc ? desc.textContent.trim() : "";
  if (!text) return;
  ensurePop();
  pop.textContent = text;
  pop.hidden = false;
  place(btn);
  void pop.offsetWidth;
  pop.classList.add("is-open");
  btn.setAttribute("aria-expanded", "true");
  openedAt = Date.now();
  current = { btn, pinned: Boolean(pinned) || Boolean(current && current.btn === btn && current.pinned) };
}

export function closeSettingHelp(opts = {}) {
  window.clearTimeout(openTimer);
  window.clearTimeout(closeTimer);
  if (!current) return;
  const { btn } = current;
  current = null;
  btn.setAttribute("aria-expanded", "false");
  if (opts.focus && btn.isConnected) btn.focus({ preventScroll: true });
  if (!pop) return;
  pop.classList.remove("is-open");
  window.clearTimeout(hideTimer);
  hideTimer = window.setTimeout(() => {
    if (!current && pop) pop.hidden = true;
  }, 140);
}

function scheduleOpen(btn) {
  window.clearTimeout(closeTimer);
  window.clearTimeout(openTimer);
  openTimer = window.setTimeout(() => openFor(btn, false), HOVER_OPEN_MS);
}

function scheduleClose() {
  window.clearTimeout(openTimer);
  window.clearTimeout(closeTimer);
  closeTimer = window.setTimeout(() => {
    if (current && !current.pinned) closeSettingHelp();
  }, HOVER_CLOSE_MS);
}

function buildButton(descId) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "set-help";
  btn.setAttribute("aria-label", t("set.helpAria"));
  btn.setAttribute("data-i18n-aria", "set.helpAria");
  btn.setAttribute("aria-describedby", descId);
  btn.setAttribute("aria-expanded", "false");
  btn.setAttribute("aria-controls", "set-help-pop");
  btn.innerHTML = icon("help", "xs");
  btn.addEventListener("mouseenter", () => scheduleOpen(btn));
  btn.addEventListener("mouseleave", () => scheduleClose());
  btn.addEventListener("focus", () => {
    if (btn.matches(":focus-visible")) openFor(btn, false);
  });
  btn.addEventListener("blur", () => {
    if (current && current.btn === btn && !current.pinned) closeSettingHelp();
  });
  btn.addEventListener("click", (e) => {
    // Кнопка живёт внутри <label>: клик не должен переключать тумблер.
    e.preventDefault();
    e.stopPropagation();
    if (current && current.btn === btn && current.pinned) closeSettingHelp();
    else openFor(btn, true);
  });
  return btn;
}

function decorate(desc) {
  if (desc.classList.contains("is-help")) return;
  const host = desc.closest(CONTAINERS);
  const title = (desc.parentElement && desc.parentElement.querySelector(TITLES))
    || (host && host.querySelector(TITLES));
  if (!host || !title) return;
  seq += 1;
  const descId = desc.id || `set-help-desc-${seq}`;
  const titleId = title.id || `set-help-title-${seq}`;
  desc.id = descId;
  title.id = titleId;
  desc.classList.add("is-help");

  const line = document.createElement("span");
  line.className = "set-help-line";
  title.parentNode.insertBefore(line, title);
  line.appendChild(title);
  line.appendChild(buildButton(descId));

  if (!host.classList.contains("dict-sec")) {
    const control = host.querySelector("select, input:not([type=hidden]), textarea");
    if (control && !line.contains(control)) {
      control.setAttribute("aria-labelledby", titleId);
      control.setAttribute("aria-describedby", descId);
    }
  }
}

export function initSettingHelp() {
  const modal = document.getElementById("modal-settings");
  if (!modal) return;
  modal.querySelectorAll("[data-help]").forEach(decorate);
  if (ready) return;
  ready = true;
  ensurePop();
  window.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || !current) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    closeSettingHelp({ focus: true });
  }, true);
  document.addEventListener("pointerdown", (e) => {
    if (!current) return;
    if (current.btn.contains(e.target) || (pop && pop.contains(e.target))) return;
    closeSettingHelp();
  }, true);
  document.addEventListener("scroll", () => {
    // Прокрутка из-за фокуса клавиатурой приходит сразу после открытия: её игнорируем.
    if (current && Date.now() - openedAt > 250) closeSettingHelp();
  }, true);
  window.addEventListener("resize", () => closeSettingHelp());
  new MutationObserver(() => {
    if (modal.classList.contains("hidden")) closeSettingHelp();
  }).observe(modal, { attributes: true, attributeFilter: ["class"] });
}
