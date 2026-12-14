/* Чистые функции выбора хоста OpenRouter (без DOM, пригодны для Node-тестов). */
"use strict";

/**
 * Проверяет, существует ли ранее выбранный tag среди endpoints модели.
 * Возвращает нормализованный выбор и признак необходимости сброса на «Авто».
 */
export function pickProviderTag(endpoints, currentTag) {
  const list = Array.isArray(endpoints) ? endpoints : [];
  const current = String(currentTag || "").trim().toLowerCase();
  if (!current) {
    return { tag: "", name: "", reset: false };
  }
  const match = list.find((ep) => String((ep && ep.tag) || "").trim().toLowerCase() === current);
  if (!match) {
    return { tag: "", name: "", reset: true };
  }
  return { tag: current, name: String(match.provider_name || ""), reset: false };
}

/**
 * Приводит сохранённый выбор к доступным endpoints; при отсутствии тега — «Авто».
 */
export function ensureProviderSelection(endpoints, currentTag) {
  const picked = pickProviderTag(endpoints, currentTag);
  return {
    tag: picked.tag,
    name: picked.name,
    reset: picked.reset,
    changed: picked.reset,
  };
}
