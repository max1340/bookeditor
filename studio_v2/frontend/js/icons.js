/* Модуль icons.js — единый набор иконок (штрих 1.5, viewBox 24). Размер задаётся классом ic-xs…ic-xl в base.css. */
"use strict";

const ICON_PATHS = {
  close: '<path d="M18 6 6 18M6 6l12 12"/>',
  more: '<path d="M5 12h.01M12 12h.01M19 12h.01"/>',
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

export const ICON_NAMES = Object.freeze(Object.keys(ICON_PATHS));
