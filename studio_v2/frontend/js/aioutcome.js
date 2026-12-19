/* Модуль aioutcome.js — единый честный итоговый статус книги по ИИ (done / done_no_ai / partial / error).
   Заголовок, баннер, значок в очереди и кнопки «Повторить с ИИ» берут тексты только отсюда,
   а состояние — из поля `ai_outcome`, которое считает бэкенд (app/core/ai_outcome.py). */
"use strict";

import { state } from "./state.js";
import { t, tp } from "./i18n.js";
import { api } from "./api.js";
import { TERMS } from "./messages.js";

/** Исход ИИ книги или null, если он ещё не известен. */
export function itemAiOutcome(it) {
  const o = it && it.ai_outcome;
  return o && typeof o === "object" && o.state ? o : null;
}

/** Книга готова, но ИИ-вычитка неполная — можно повторить. */
export function isAiRetryable(it) {
  const o = itemAiOutcome(it);
  return Boolean(it && it.status === "done" && o && o.can_retry_ai);
}

/** Книги очереди, у которых ИИ-вычитка неполная. */
export function retryableAiItems() {
  return (state.queue || []).filter((x) => x && x.status !== "running" && !x.retry_queued && isAiRetryable(x));
}

/** Убирает книги из очереди повторов. */
export async function cancelRetryAi(ids) {
  if (!api() || !api().cancel_retry_ai) return null;
  const res = await api().cancel_retry_ai(ids);
  const gone = new Set((res && res.removed) || []);
  for (const x of state.queue || []) if (gone.has(x.id)) x.retry_queued = false;
  return res;
}

/** Заголовок итога («Готово», «Готово без ИИ (ИИ недоступен)», «Частично вычитано (N…)», «Ошибка»). */
export function aiOutcomeTitle(o, usedAi = false) {
  const st = o && o.state;
  if (st === "done_no_ai") return t("ai.outcome.doneNoAi");
  if (st === "partial") {
    const n = Number(o.unverified || 0);
    return n > 0
      ? t("ai.outcome.partialN", { paragraphs: tp("plural.paragraphs", n) })
      : t("ai.outcome.partial");
  }
  if (st === "error") return t("ai.outcome.error");
  return usedAi ? t("res.doneWithAiLabel") : TERMS.scenarioTypoOnlyDone;
}

/** Короткая метка для значка книги в очереди. */
export function aiOutcomeShort(o) {
  if (!o) return "";
  if (o.state === "done_no_ai") return t("ai.outcome.shortNoAi");
  if (o.state === "partial") return t("ai.outcome.shortPartial");
  return "";
}

/** Причина неполной вычитки (человеческим языком). */
function reasonText(reason) {
  if (reason === "rate_limit") return t("ai.reason.rateLimit");
  if (reason === "quota") return t("ai.reason.quota");
  if (reason === "auth") return t("ai.reason.auth");
  if (reason === "invalid_response") return t("ai.reason.invalidResponse");
  return t("ai.reason.offline");
}

/** Текст баннера под заголовком: причина + что это значит + что делать. */
export function aiOutcomeBanner(o) {
  if (!o || (o.state !== "done_no_ai" && o.state !== "partial")) return "";
  const tail = o.state === "partial" ? t("ai.banner.partialTail") : t("ai.banner.noAiTail");
  return `${reasonText(o.reason)} ${tail}`;
}

/** Части баннера: короткий заголовок, причина одним предложением и «Подробнее» (хвост + совет). */
export function aiBannerParts(o) {
  if (!o || (o.state !== "done_no_ai" && o.state !== "partial")) return null;
  const n = Number(o.unverified || 0);
  const title = o.state === "done_no_ai"
    ? t("ai.banner.titleNoAi")
    : (n > 0 ? t("ai.banner.titlePartialN", { paragraphs: tp("plural.paragraphs", n) }) : t("ai.banner.titlePartial"));
  const tail = o.state === "partial" ? t("ai.banner.partialTail") : t("ai.banner.noAiTail");
  const hint = aiRateLimitHint(o);
  return { title, text: reasonText(o.reason), details: hint ? `${tail} ${hint}` : tail };
}

/** Подсказка про лимиты бесплатных моделей: показываем только при ограничении запросов. */
export function aiRateLimitHint(o) {
  if (o && o.reason === "quota") return t("ai.hint.quota");
  return o && o.reason === "rate_limit" ? t("ai.hint.freeLimits") : "";
}

// Книги, чей запрос на повтор сейчас в полёте (защита от двойного клика; другие книги не блокируются).
const _retryPending = new Set();

/** Запускает «Повторить с ИИ» для книг (без ids — для всех недообработанных). Во время работы ставит в очередь повторов. */
export async function retryAi(ids, { showToast } = {}) {
  if (!api() || !api().retry_ai) return null;
  const all = Array.isArray(ids) && ids.length ? ids : retryableAiItems().map((x) => x.id);
  const list = all.filter((id) => !_retryPending.has(id));
  if (!list.length) return null;
  list.forEach((id) => _retryPending.add(id));
  try {
    if (!state.running) {
      const pf = api().preflight_check ? await api().preflight_check({ item_ids: list }) : { ready: true };
      if (pf && pf.ready === false) {
        if (showToast) showToast(pf.message || t("ai.retry.notReady"), "warn");
        return pf;
      }
    }
    const res = await api().retry_ai(list);
    if (res && res.ok) {
      const queued = Array.isArray(res.queued) ? res.queued : [];
      for (const x of state.queue || []) if (queued.includes(x.id)) x.retry_queued = true;
      if (queued.length) {
        if (showToast) showToast(t("ai.retry.queuedToast", { books: tp("plural.books", queued.length) }), "ok");
      } else {
        state.libraryOpen = false;
        state.checkpointAction = "resume";
        if (showToast) showToast(t("ai.retry.started", { books: tp("plural.books", list.length) }), "ok");
      }
    } else if (res && res.message && showToast) {
      showToast(res.message, "warn");
    }
    return res;
  } finally {
    list.forEach((id) => _retryPending.delete(id));
  }
}
