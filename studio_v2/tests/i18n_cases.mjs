import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import ru from "../frontend/js/locales/ru.js";
import en from "../frontend/js/locales/en.js";
import { detectSystemLang, getLang, initLangFromStorage, normalizeLang, pluralFormEn, pluralFormRu, setLang, t, tp } from "../frontend/js/i18n.js";
import { formatBytes, formatDuration, formatNumber } from "../frontend/js/messages.js";
import { formatEtaRu, formatProofreadModeRu, formatSaveModeRu, normalizeAuthorDisplay } from "../frontend/js/utils.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const FRONTEND_DIR = path.resolve(__dirname, "../frontend");

function placeholders(str) {
  return [...String(str).matchAll(/\{([a-zA-Z0-9_]+)\}/g)].map((m) => m[1]).sort();
}

// 1. Parity between ru.js and en.js (allowing CLDR plural form differences)
const ruKeys = new Set(Object.keys(ru));
const enKeys = new Set(Object.keys(en));
const cldrRuOnly = (k) => k.startsWith("plural.") && (k.endsWith(".few") || k.endsWith(".many"));
const cldrEnOnly = (k) => k.startsWith("plural.") && k.endsWith(".other");

const missingInEn = [...ruKeys].filter((k) => !enKeys.has(k) && !cldrRuOnly(k));
const missingInRu = [...enKeys].filter((k) => !ruKeys.has(k) && !cldrEnOnly(k));
assert.deepEqual(missingInEn, [], `Keys missing in en.js: ${missingInEn.join(", ")}`);
assert.deepEqual(missingInRu, [], `Keys missing in ru.js: ${missingInRu.join(", ")}`);

// 2. Placeholder parity and zero Cyrillic leaks in en.js (except set.langRu autonym)
for (const k of ruKeys) {
  if (!enKeys.has(k)) continue;
  assert.deepEqual(
    placeholders(en[k]),
    placeholders(ru[k]),
    `Placeholder mismatch for key "${k}": ru=${JSON.stringify(placeholders(ru[k]))} en=${JSON.stringify(placeholders(en[k]))}`,
  );
}
const cyrillicInEn = Object.entries(en)
  .filter(([k, v]) => k !== "set.langRu" && typeof v === "string" && /[А-Яа-яЁё]/.test(v));
assert.deepEqual(cyrillicInEn, [], `Cyrillic leaked in en.js: ${JSON.stringify(cyrillicInEn)}`);

// 3. All data-i18n* keys in index.html exist in both ru.js and en.js
const html = fs.readFileSync(path.join(FRONTEND_DIR, "index.html"), "utf8");
const usedKeys = new Set();
for (const m of html.matchAll(/data-i18n(?:-[a-z-]+)?="([^"]+)"/g)) {
  usedKeys.add(m[1]);
}

// 4. All t()/tr()/tp() keys in frontend/js/*.js exist in both ru.js and en.js
const jsDir = path.join(FRONTEND_DIR, "js");
for (const file of fs.readdirSync(jsDir)) {
  if (!file.endsWith(".js")) continue;
  const txt = fs.readFileSync(path.join(jsDir, file), "utf8");
  for (const m of txt.matchAll(/\b(?:t|tr)\(\s*"([^"]+)"/g)) usedKeys.add(m[1]);
  for (const m of txt.matchAll(/\btp\(\s*"([^"]+)"/g)) usedKeys.add(`${m[1]}.one`);
}
const missingUsedRu = [...usedKeys].filter((k) => !ruKeys.has(k));
const missingUsedEn = [...usedKeys].filter((k) => !enKeys.has(k));
assert.deepEqual(missingUsedRu, [], `Used keys missing in ru.js: ${missingUsedRu.join(", ")}`);
assert.deepEqual(missingUsedEn, [], `Used keys missing in en.js: ${missingUsedEn.join(", ")}`);

// 5. Functional checks for i18n helpers & formatters
assert.equal(normalizeLang("en-US"), "en");
assert.equal(normalizeLang("ru-RU"), "ru");
assert.equal(normalizeLang("de"), "ru");

// 5a. Язык по системе: русский только для ru*, любой другой — английский (как в установщике)
function withNavigator(languages, fn) {
  const saved = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  Object.defineProperty(globalThis, "navigator", { value: { languages, language: languages[0] }, configurable: true });
  try {
    return fn();
  } finally {
    if (saved) Object.defineProperty(globalThis, "navigator", saved);
    else delete globalThis.navigator;
  }
}
assert.equal(withNavigator(["ru-RU", "en-US"], detectSystemLang), "ru");
assert.equal(withNavigator(["en-US", "ru"], detectSystemLang), "en");
assert.equal(withNavigator(["de-DE"], detectSystemLang), "en");
assert.equal(withNavigator(["en-GB"], () => initLangFromStorage()), "en"); // без localStorage — язык системы
setLang("ru");

assert.equal(pluralFormRu(1), "one");
assert.equal(pluralFormRu(2), "few");
assert.equal(pluralFormRu(5), "many");
assert.equal(pluralFormRu(11), "many");
assert.equal(pluralFormEn(1), "one");
assert.equal(pluralFormEn(2), "other");

setLang("ru");
assert.equal(getLang(), "ru");
assert.equal(t("set.title"), "Настройки");
assert.equal(tp("plural.files", 2), "2 файла");
assert.equal(formatBytes(1536), "2 КБ");
assert.equal(formatDuration(65), "1 мин 5 с");
assert.equal(formatEtaRu(90), "~1 мин 30 сек");
assert.equal(formatSaveModeRu("library", ""), "Библиотека книг");
assert.equal(formatProofreadModeRu("smart", true), "Умная (предфильтр)");
assert.equal(normalizeAuthorDisplay(""), "Без автора");
assert.ok(formatNumber(12345).includes("12"));

setLang("en");
assert.equal(getLang(), "en");
assert.equal(t("set.title"), "Settings");
assert.equal(tp("plural.files", 1), "1 file");
assert.equal(tp("plural.files", 2), "2 files");
assert.equal(formatBytes(1536), "2 KB");
assert.equal(formatDuration(65), "1m 5s");
assert.equal(formatEtaRu(90), "~1m 30s");
assert.equal(formatSaveModeRu("library", ""), "Book library");
assert.equal(formatProofreadModeRu("smart", true), "Smart (pre-filtered)");
assert.equal(normalizeAuthorDisplay(""), "Unknown author");
assert.equal(formatNumber(12345), "12,345");

setLang("ru");
console.log(`i18n_cases.mjs passed (${ruKeys.size} ru keys, ${enKeys.size} en keys, ${usedKeys.size} used keys).`);
