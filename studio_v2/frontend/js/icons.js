/* Модуль icons.js — единый набор иконок (штрих 1.5, viewBox 24). Размер задаётся классом ic-xs…ic-xl в base.css. */
"use strict";

const ICON_PATHS = {
  close: '<path d="M18 6 6 18M6 6l12 12"/>',
  more: '<g fill="currentColor" stroke="none"><circle cx="5" cy="12" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="19" cy="12" r="1.8"/></g>',
  back: '<path d="M19 12H5"/><path d="m12 19-7-7 7-7"/>',
  up: '<path d="M12 19V5"/><path d="m5 12 7-7 7 7"/>',
  down: '<path d="M12 5v14"/><path d="m19 12-7 7-7-7"/>',
  check: '<polyline points="20 6 9 17 4 12"/>',
  "chevron-right": '<polyline points="9 6 15 12 9 18"/>',
  "chevron-down": '<polyline points="6 9 12 15 18 9"/>',
  alert: '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="2"/>',
  folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  file: '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  play: '<polygon points="6 3 20 12 6 21 6 3"/>',
  spinner: '<path d="M21 12a9 9 0 1 1-6.219-8.56"/>',
  book: '<path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v20H6.5a2.5 2.5 0 0 1 0-5H20"/>',
  stats: '<path d="M3 3v18h18"/><path d="M7 16v-5"/><path d="M12 16V7"/><path d="M17 16v-8"/>',
  eye: '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>',
  unsaved: '<path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2Z"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
  pencil: '<path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/>',
  star: '<path d="M12 3.5l2.6 5.3 5.9.9-4.25 4.1 1 5.8L12 16.85 6.75 19.6l1-5.8L3.5 9.7l5.9-.9z"/>',
  retry: '<path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/>',
  swap:'<path d="M7 7h13m0 0-3.5-3.5M20 7l-3.5 3.5M17 17H4m0 0 3.5 3.5M4 17l3.5-3.5"/>',
  help: '<circle cx="12" cy="12" r="9"/><path d="M9.6 9.4a2.5 2.5 0 0 1 4.8 1c0 1.6-2.4 2-2.4 3.6"/><path d="M12 17h.01"/>',
  search: '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
  "eye-off":'<path d="M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 10 8 10 8a18.5 18.5 0 0 1-2.16 3.19"/><path d="M14.12 14.12a3 3 0 1 1-4.24-4.24"/><path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-10-8-10-8a18.45 18.45 0 0 1 5.06-5.94"/><path d="M2 2l20 20"/>',
};

const ICON_SIZES = new Set(["xs", "sm", "md", "lg", "xl"]);

/**
 * Возвращает SVG-строку иконки.
 * @param {string} name — ключ из ICON_PATHS (close, more, back, up, down, check, …)
 * @param {string} size — xs | sm | md | lg | xl (класс ic-<size>)
 * @param {string} extraClass — дополнительные классы
 */
export function icon(name, size = "sm", extraClass = "") {
  const body = ICON_PATHS[name];
  if (!body) return "";
  const sz = ICON_SIZES.has(size) ? size : "sm";
  const cls = `ic ic-${sz}${extraClass ? " " + extraClass : ""}`;
  return `<svg class="${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;
}

/**
 * Кольцо прогресса — единый индикатор «в работе» (шапка, очередь, библиотека).
 * Тонкая дуга без заливки; подложка и цвета — в .ring (base.css). Дуга задаётся
 * через stroke-dashoffset при pathLength=100, поэтому меняется плавно.
 * @param {number} pct — 0..100
 * @param {{size?: "sm"|"md", paused?: boolean, extraClass?: string}} opts — md=16px, sm=14px
 */
export function progressRing(pct = 0, opts = {}) {
  const p = Math.max(0, Math.min(100, Math.round(Number(pct) || 0)));
  const size = opts.size === "sm" ? "sm" : "md";
  const cls = `ring ring-${size}${opts.paused ? " is-paused" : ""}${opts.extraClass ? " " + opts.extraClass : ""}`;
  return `<svg class="${cls}" viewBox="0 0 16 16" aria-hidden="true"><circle class="ring-track" cx="8" cy="8" r="6.25"/><circle class="ring-arc" cx="8" cy="8" r="6.25" pathLength="100" stroke-dashoffset="${100 - p}" transform="rotate(-90 8 8)"/></svg>`;
}

/** Обновляет дугу уже нарисованного кольца без перерисовки (чтобы работал transition). */
export function setRingProgress(root, pct) {
  if (!root) return;
  const arc = root.matches && root.matches(".ring") ? root.querySelector(".ring-arc") : root.querySelector(".ring .ring-arc");
  if (!arc) return;
  const p = Math.max(0, Math.min(100, Math.round(Number(pct) || 0)));
  arc.style.strokeDashoffset = String(100 - p);
}

export const ICON_NAMES =Object.freeze(Object.keys(ICON_PATHS));
