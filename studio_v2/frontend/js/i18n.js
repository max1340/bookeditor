/* Zero-dependency frontend i18n runtime (ES module, Node.js safe). */
"use strict";

import RU_LOCALE from "./locales/ru.js";
import EN_LOCALE from "./locales/en.js";

export const SUPPORTED_LANGS = Object.freeze(["ru", "en"]);
export const DEFAULT_LANG = "ru";
export const STORAGE_KEY = "fb2_studio_ui_lang";

const LOCALES = {
  ru: RU_LOCALE,
  en: EN_LOCALE,
};

let currentLang = DEFAULT_LANG;
const listeners = new Set();

export function normalizeLang(lang) {
  const raw = String(lang || "").trim().toLowerCase();
  if (raw.startsWith("en")) return "en";
  return DEFAULT_LANG;
}

export function getLang() {
  return currentLang;
}

/** Язык системы/браузера: русский — только если системный язык русский, иначе английский. */
export function detectSystemLang() {
  try {
    if (typeof navigator !== "undefined") {
      const list = Array.isArray(navigator.languages) && navigator.languages.length
        ? navigator.languages
        : [navigator.language];
      const first = String(list[0] || "").trim().toLowerCase();
      if (first) return first.startsWith("ru") ? "ru" : "en";
    }
  } catch (_e) {
    // navigator may be unavailable (Node tests).
  }
  return DEFAULT_LANG;
}

export function initLangFromStorage() {
  let saved = "";
  try {
    if (typeof localStorage !== "undefined") saved = localStorage.getItem(STORAGE_KEY) || "";
  } catch (_e) {
    // Ignore storage access errors in restricted environments.
  }
  // Нет сохранённого выбора (первый запуск, обновление, новый порт локального сервера) — берём язык системы.
  currentLang = saved ? normalizeLang(saved) : detectSystemLang();
  try {
    if (typeof document !== "undefined" && document.documentElement) {
      document.documentElement.lang = currentLang;
    }
  } catch (_e) {
    // Ignore DOM errors.
  }
  return currentLang;
}

export function setLang(lang, opts = {}) {
  const next = normalizeLang(lang);
  const changed = next !== currentLang;
  currentLang = next;
  try {
    if (typeof document !== "undefined" && document.documentElement) {
      document.documentElement.lang = next;
    }
    if (opts.persistStorage !== false && typeof localStorage !== "undefined") {
      localStorage.setItem(STORAGE_KEY, next);
    }
  } catch (_e) {
    // Ignore storage/DOM errors.
  }
  if (changed && !opts.silent) {
    listeners.forEach((fn) => {
      try {
        fn(next);
      } catch (_e) {
        // Listener errors must not break language switching.
      }
    });
  }
  return next;
}

export function onLangChange(fn) {
  if (typeof fn !== "function") return () => {};
  listeners.add(fn);
  return () => listeners.delete(fn);
}

function formatParams(str, params) {
  if (!params || typeof params !== "object") return str;
  return String(str).replace(/\{([a-zA-Z0-9_]+)\}/g, (match, key) => {
    if (Object.prototype.hasOwnProperty.call(params, key) && params[key] !== undefined && params[key] !== null) {
      return String(params[key]);
    }
    return match;
  });
}

export function t(key, params = null) {
  const dict = LOCALES[currentLang] || LOCALES[DEFAULT_LANG];
  let val = Object.prototype.hasOwnProperty.call(dict, key) ? dict[key] : undefined;
  if (val === undefined) {
    val = Object.prototype.hasOwnProperty.call(LOCALES[DEFAULT_LANG], key)
      ? LOCALES[DEFAULT_LANG][key]
      : key;
  }
  return formatParams(val, params);
}

export function pluralFormRu(n) {
  const abs = Math.abs(Math.trunc(Number(n) || 0));
  const m10 = abs % 10;
  const m100 = abs % 100;
  if (m10 === 1 && m100 !== 11) return "one";
  if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return "few";
  return "many";
}

export function pluralFormEn(n) {
  return Math.abs(Math.trunc(Number(n) || 0)) === 1 ? "one" : "other";
}

/**
 * Pluralized translation: expects keys `${key}.one`, `${key}.few`, `${key}.many` for RU
 * and `${key}.one`, `${key}.other` for EN.
 */
export function tp(key, count, params = null) {
  const form = currentLang === "en" ? pluralFormEn(count) : pluralFormRu(count);
  const fullKey = `${key}.${form}`;
  const merged = { count, n: count, ...(params || {}) };
  return t(fullKey, merged);
}

export function applyDomTranslations(root = typeof document !== "undefined" ? document : null) {
  if (!root || typeof root.querySelectorAll !== "function") return;
  root.querySelectorAll("[data-i18n]").forEach((el) => {
    const key = el.getAttribute("data-i18n");
    if (key) el.textContent = t(key);
  });
  root.querySelectorAll("[data-i18n-html]").forEach((el) => {
    const key = el.getAttribute("data-i18n-html");
    if (key) el.innerHTML = t(key);
  });
  root.querySelectorAll("[data-i18n-title]").forEach((el) => {
    const key = el.getAttribute("data-i18n-title");
    if (key) el.setAttribute("title", t(key));
  });
  root.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
    const key = el.getAttribute("data-i18n-placeholder");
    if (key) el.setAttribute("placeholder", t(key));
  });
  root.querySelectorAll("[data-i18n-aria]").forEach((el) => {
    const key = el.getAttribute("data-i18n-aria");
    if (key) el.setAttribute("aria-label", t(key));
  });
}
