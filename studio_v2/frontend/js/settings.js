/* Модуль settings.js — выделен из прежнего app.js без изменения поведения (no build step). */
"use strict";

import { $, state } from "./state.js";
import { escapeHtml, formatCostUsdShort, formatDurationHuman, formatLibDate, formatPriceRateRu, formatProofreadModeRu, formatRateNumber, formatSaveModeRu, formatShortModelName, formatSpacedInt, formatTokensCompact, normalizeAuthorDisplay } from "./utils.js";
import { api } from "./api.js";
import { defaultFormat, formatLabel, sidecarSuffix } from "./formats.js";
import { TERMS } from "./messages.js";
import { icon } from "./icons.js";
import { renderSettingsUpdateBlock } from "./updater.js";
import { setSaveMode, showToast, syncTaskControlsUI, updateLibraryDirLabels } from "./main.js";
import { pickProviderTag } from "./provider_utils.js";
import { MAX_IDS_PER_PROVIDER, MAX_MODEL_ID_LEN, applyModelPrefs, getProviderPrefs, isEmptyProviderPrefs, prefsWithPinned, sanitizeProviderPrefs, validateCustomModelId } from "./model_prefs.js";

export const FALLBACK_PROVIDER_DEFS = [
  {
    id: "local",
    label: "Локальный",
    title: "Локальный сервер",
    default_url: "http://127.0.0.1:1337/v1",
    is_local: true,
    requires_key: false,
    key_hint: "Для локального запуска ключ обычно не нужен (бесплатно).",
    description: "Atomic Chat, LM Studio, Ollama на вашем ПК.",
  },
  {
    id: "openrouter",
    label: "OpenRouter",
    title: "OpenRouter",
    default_url: "https://openrouter.ai/api/v1",
    is_local: false,
    requires_key: true,
    key_hint: "Ключ API с openrouter.ai/keys. Цены подтягиваются автоматически.",
    description: "Gemini, Claude, GPT, DeepSeek и бесплатные модели.",
  },
  {
    id: "google",
    label: "Google Gemini",
    title: "Google Gemini API",
    default_url: "https://generativelanguage.googleapis.com/v1beta/openai",
    is_local: false,
    requires_key: true,
    key_hint: "Ключ из Google AI Studio (aistudio.google.com/apikey).",
    description: "Прямой API Google AI Studio (Gemini Flash / Pro).",
  },
  {
    id: "custom",
    label: "Свой API",
    title: "Свой OpenAI-совместимый API",
    default_url: "https://api.openai.com/v1",
    is_local: false,
    requires_key: false,
    key_hint: "API-ключ вашего OpenAI-совместимого провайдера.",
    description: "OpenAI, DeepSeek, Groq, Together и другие API.",
  },
];

export function getProviderDefs() {
  return Array.isArray(state.providerDefs) && state.providerDefs.length
    ? state.providerDefs
    : FALLBACK_PROVIDER_DEFS;
}

export function getProviderDef(pid) {
  const clean = String(pid || "local").toLowerCase();
  return getProviderDefs().find((p) => p.id === clean) || FALLBACK_PROVIDER_DEFS[0];
}

export function getProviderSlot(pid) {
  const clean = String(pid || "local").toLowerCase();
  const pdef = getProviderDef(clean);
  const provs = (state.settings && state.settings.providers) || {};
  const slot = provs[clean] || {};
  const activePid = String((state.settings && state.settings.active_provider) || "local").toLowerCase();
  let cache = Array.isArray(slot.models_cache) ? slot.models_cache : [];
  if (!cache.length && clean === activePid) {
    if (Array.isArray(state.modelsMeta) && state.modelsMeta.length) {
      cache = state.modelsMeta;
    } else if (Array.isArray(state.models) && state.models.length) {
      cache = state.models.map((id) => ({
        id,
        name: id,
        input_per_1m: pdef.is_local ? 0 : null,
        output_per_1m: pdef.is_local ? 0 : null,
        is_local: Boolean(pdef.is_local),
        price_source: pdef.is_local ? "local" : "unknown",
      }));
    }
  }
  return {
    base_url: slot.base_url || (clean === activePid ? state.settings.base_url : "") || pdef.default_url,
    api_key: slot.api_key != null ? slot.api_key : (clean === activePid ? (state.settings.api_key || "") : ""),
    model: slot.model || (clean === activePid ? (state.settings.model || "") : ""),
    models_cache: cache,
  };
}

export function resolveClientPricing(pid, modelId) {
  const cleanPid = String(pid || "local").toLowerCase();
  const pdef = getProviderDef(cleanPid);
  if (pdef.is_local) {
    return { input_per_1m: 0, output_per_1m: 0, is_local: true, price_source: "local" };
  }
  const slot = getProviderSlot(cleanPid);
  const item = (slot.models_cache || []).find((m) => m.id === modelId);
  if (item && item.input_per_1m != null && item.output_per_1m != null) {
    return {
      input_per_1m: item.input_per_1m,
      output_per_1m: item.output_per_1m,
      is_local: false,
      price_source: item.price_source || "api",
    };
  }
  const activePid = String((state.settings && state.settings.active_provider) || "local").toLowerCase();
  if (cleanPid === activePid && state.activePricing && state.settings.model === modelId) {
    return state.activePricing;
  }
  if (String(modelId || "").toLowerCase().endsWith(":free")) {
    return { input_per_1m: 0, output_per_1m: 0, is_local: false, price_source: "catalog" };
  }
  return { input_per_1m: null, output_per_1m: null, is_local: false, price_source: "unknown" };
}

export function formatCompactPriceTag(item, isLocal = false) {
  if (isLocal || (item && item.is_local)) return { text: "Локально", free: true };
  if (!item || item.input_per_1m == null || item.output_per_1m == null) {
    if (item && String(item.id || "").toLowerCase().endsWith(":free")) {
      return { text: "Бесплатно", free: true };
    }
    return { text: "", free: false };
  }
  if (Number(item.input_per_1m) === 0 && Number(item.output_per_1m) === 0) {
    return { text: "Бесплатно", free: true };
  }
  return {
    text: `$${formatRateNumber(item.input_per_1m)} / $${formatRateNumber(item.output_per_1m)}`,
    free: false,
  };
}

export function formatProviderPrefix(pid) {
  const clean = String(pid || "local").toLowerCase();
  if (clean === "openrouter") return "OR";
  if (clean === "google") return "Gemini";
  if (clean === "custom") return "API";
  return "";
}

// Санитизация настроек батчинга и параллельности (бэкенд поддерживает те же диапазоны).
// 0 = Авто для batch_size, batch_char_budget и ai_concurrency.
export function sanitizeBatchSize(value) {
  const n = Number(value);
  if (!Number.isFinite(n) || n <= 0) return 0;
  return Math.max(1, Math.min(120, Math.round(n)));
}

export function sanitizeBatchCharBudget(value) {
  const n = Number(value);
  if (!Number.isFinite(n) || n <= 0) return 0;
  return Math.max(1000, Math.min(20000, Math.round(n)));
}

export function sanitizeAiConcurrency(value) {
  const n = Number(value);
  if (!Number.isFinite(n) || n <= 0) return 0;
  return Math.max(1, Math.min(16, Math.round(n)));
}

export function sanitizeParallelBooks(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return 1;
  return Math.max(1, Math.min(3, Math.round(n)));
}

export function syncParallelBooksUI(value) {
  const val = sanitizeParallelBooks(value != null ? value : (state.settings && state.settings.max_parallel_books));
  const seg = $("parallel-books-seg");
  if (!seg) return;
  seg.querySelectorAll("[data-parallel]").forEach((btn) => {
    const active = Number(btn.dataset.parallel) === val;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-pressed", String(active));
  });
}

// Рендер индикатора подключения ИИ в шапке: точка + короткий статус.
// Название модели не показываем — оно в подсказке и в окне выбора модели.

export function renderHeaderAiStatus() {
  const pill = $("header-ai-pill");
  const txt = $("header-ai-text");
  const useAi = Boolean(state.settings.use_ai);
  pill.classList.remove("is-idle", "is-ok", "is-busy", "is-warn", "is-err");

  syncTaskControlsUI();
  refreshCostEstimate();

  if (!useAi) {
    pill.classList.add("is-idle");
    txt.textContent = "Без ИИ";
    pill.title = "Выбран сценарий без нейросети. Нажмите, чтобы выбрать модель для сценариев с ИИ";
    return;
  }

  const c = state.connection || {};
  const activePid = String((state.settings && state.settings.active_provider) || c.provider_id || "local").toLowerCase();
  const pdef = getProviderDef(activePid);
  const fullModel = c.model || state.settings.model || "";
  const pref = formatProviderPrefix(activePid);
  const hostName = activePid === "openrouter"
    ? String((state.settings && state.settings.openrouter_provider_name) || "").trim()
    : "";
  const hostHint = hostName ? ` · хост: ${hostName}` : "";
  const lat = c.latency_ms != null ? `${c.latency_ms} мс` : "—";
  const pricing = resolveClientPricing(activePid, fullModel);
  const rateHint = formatPriceRateRu(pricing);
  const modelLine = fullModel ? `${pdef.title}: ${fullModel}${hostHint}` : pdef.title;

  if (c.connected && state.running) {
    pill.classList.add("is-busy");
    txt.textContent = "ИИ работает";
    pill.title = `${modelLine} · ${rateHint} · Нажмите для выбора модели`;
  } else if (c.connected) {
    pill.classList.add("is-ok");
    txt.textContent = "ИИ подключён";
    pill.title = `Подключено (${modelLine}) · ${rateHint} · Отклик: ${lat}. Нажмите для выбора модели`;
  } else if (c.kind === "auth") {
    pill.classList.add("is-err");
    txt.textContent = "Ошибка ключа";
    pill.title = `${c.message || "Неверный API-ключ"} (${modelLine}) — нажмите для смены модели или настройки`;
  } else if (c.kind === "offline" || c.kind === "connection") {
    pill.classList.add("is-warn");
    txt.textContent = "Нет связи";
    pill.title = `${c.message || "Сервер ИИ не отвечает"} (${modelLine}) — нажмите для смены модели`;
  } else {
    pill.classList.add("is-warn");
    txt.textContent = fullModel ? "Не проверено" : "Выбрать модель";
    pill.title = fullModel
      ? `${modelLine} · ${rateHint}. Нажмите для выбора модели`
      : `${pref ? `${pref}: ` : ""}нажмите, чтобы быстро выбрать провайдера и модель`;
  }
}

export let costSeq = 0;

export let costTimer = 0;

export function refreshCostEstimate() {
  clearTimeout(costTimer);
  costTimer = setTimeout(runCostEstimate, 120);
}

export async function runCostEstimate() {
  const box = $("run-cost-box");
  if (!box) return;
  if (!api() || state.running || !state.queue.length) {
    box.classList.add("hidden");
    return;
  }
  const seq = ++costSeq;
  let res = null;
  try {
    res = await api().get_cost_estimate(currentRunOptions());
  } catch (_e) {
    res = null;
  }
  if (seq !== costSeq) return;
  if (!res || !res.ok) {
    box.classList.add("hidden");
    return;
  }
  $("run-cost-text").textContent = res.text || "";
  const warn = $("run-cost-warn");
  warn.textContent = res.warning || "";
  warn.classList.toggle("hidden", !res.warning);
  box.classList.remove("hidden");
}

export const KEY_HELP = {
  openrouter: {
    steps: [
      "Откройте страницу ключей OpenRouter и войдите в аккаунт.",
      "Нажмите «Create Key», задайте имя и скопируйте ключ (он начинается с sk-or-).",
      "Вставьте ключ в поле выше и нажмите «Проверить подключение».",
    ],
    link: "https://openrouter.ai/keys",
    linkLabel: "Открыть openrouter.ai/keys",
  },
  google: {
    steps: [
      "Откройте Google AI Studio и войдите в свой аккаунт Google.",
      "Нажмите «Create API key» и выберите проект.",
      "Скопируйте ключ (он начинается с AIza) и вставьте его в поле выше.",
    ],
    link: "https://aistudio.google.com/apikey",
    linkLabel: "Открыть Google AI Studio",
  },
  local: {
    steps: [
      "Установите LM Studio, Ollama или Atomic Chat на этот ПК.",
      "Запустите сервер и загрузите модель.",
      "Ключ обычно не нужен — нажмите «Проверить подключение».",
    ],
    link: "",
    linkLabel: "",
  },
  custom: {
    steps: [
      "Получите ключ в кабинете вашего OpenAI-совместимого сервиса.",
      "Укажите адрес сервера в «Расширенные → Адрес сервера».",
      "Вставьте ключ в поле выше и проверьте подключение.",
    ],
    link: "",
    linkLabel: "",
  },
};

export function toggleKeyHelp(forceOpen = null) {
  const pop = $("key-help-pop");
  const btn = $("btn-key-help");
  if (!pop || !btn) return;
  const next = forceOpen !== null ? Boolean(forceOpen) : pop.classList.contains("hidden");
  if (next) {
    const pid = String(state.editingProvider || "local").toLowerCase();
    const help = KEY_HELP[pid] || KEY_HELP.custom;
    pop.innerHTML = `
      <div class="key-help-title">Как получить ключ</div>
      <ol class="key-help-steps">${help.steps.map((s) => `<li>${escapeHtml(s)}</li>`).join("")}</ol>
      ${help.link ? `<button class="btn btn-secondary btn-xs key-help-link" type="button">${escapeHtml(help.linkLabel)}</button>` : ""}`;
    const linkBtn = pop.querySelector(".key-help-link");
    if (linkBtn) {
      linkBtn.addEventListener("click", () => {
        if (api()) api().open_external_url(help.link);
      });
    }
  }
  pop.classList.toggle("hidden", !next);
  btn.setAttribute("aria-expanded", String(next));
}

export async function copyPlainText(txt) {
  try {
    await navigator.clipboard.writeText(txt);
    showToast("Скопировано в буфер обмена", "ok");
  } catch (_) {
    const ta = document.createElement("textarea");
    ta.value = txt;
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
      showToast("Скопировано в буфер обмена", "ok");
    } catch (__) {
      showToast("Не удалось скопировать", "warn");
    } finally {
      ta.remove();
    }
  }
}

// Действие над строкой модели: закрепить/открепить.
function buildModelRowActionsHtml(m) {
  const id = escapeHtml(m.id);
  const pinned = Boolean(m.pinned);
  const parts = [];
  const pinLabel = pinned ? "Открепить" : "Закрепить";
  parts.push(`<button class="qm-act qm-act-pin ${pinned ? "is-on" : ""}" type="button" data-model-act="${pinned ? "unpin" : "pin"}" data-model-id="${id}" aria-pressed="${String(pinned)}" title="${pinLabel}" aria-label="${pinLabel}">${icon("star", "sm")}</button>`);
  return `<span class="qm-row-actions">${parts.join("")}</span>`;
}

export function buildModelRowsHtml(list, pdef, selectedId, attrName, opts = {}) {
  const withActions = opts.actions !== false;
  return list.map((m) => {
    const selected = Boolean(selectedId) && m.id === selectedId;
    const price = formatCompactPriceTag(m, pdef.is_local);
    // Метаданные одной строкой обычного текста: «Универсальная · 1,05M контекст»
    const subParts = [];
    if (m.custom) subParts.push("Своя");
    if (m.name && m.name !== m.id) subParts.push(m.name);
    if (m.context_length) subParts.push(`${formatTokensCompact(m.context_length)} контекст`);
    const priceCols = !price.free && price.text.includes(" / ") ? price.text.split(" / ") : null;
    const priceHtml = !price.text ? ""
      : priceCols
        ? `<span class="qm-price"><span class="qm-price-in" title="Вход, за 1M токенов">${escapeHtml(priceCols[0])}</span><span class="qm-price-out" title="Выход, за 1M токенов">${escapeHtml(priceCols[1])}</span></span>`
        : `<span class="qm-price ${price.free ? "is-free" : ""}">${escapeHtml(price.text)}</span>`;
    const itemHtml = `<button class="qm-item ${selected ? "is-selected" : ""}" type="button" role="option" aria-selected="${String(selected)}" ${attrName}="${escapeHtml(m.id)}">
      <span class="qm-item-main">
        <span class="qm-item-id" title="${escapeHtml(m.id)}">${escapeHtml(m.id)}</span>
        ${subParts.length ? `<span class="qm-item-sub">${escapeHtml(subParts.join(" · "))}</span>` : ""}
      </span>
      ${priceHtml}
      ${selected ? icon("check", "sm", "qm-check") : '<span class="qm-check" aria-hidden="true"></span>'}
    </button>`;
    if (!withActions) return itemHtml;
    return `<div class="qm-row ${m.pinned ? "is-pinned" : ""} ${m.custom ? "is-custom" : ""}" role="presentation">${itemHtml}${buildModelRowActionsHtml(m)}</div>`;
  }).join("");
}

// Состояние формы «Добавить модель…» для двух списков: быстрый выбор в шапке и настройки.
const modelAddForm = {
  quick: { open: false, value: "" },
  settings: { open: false, value: "" },
};

function buildModelToolsHtml(listKind, hasPrefs) {
  const form = modelAddForm[listKind] || { open: false, value: "" };
  const resetHtml = hasPrefs
    ? `<button class="qm-tool-btn" type="button" data-model-act="reset" title="Открепить все закреплённые модели">Сбросить закреплённые</button>`
    : "";
  if (!form.open) {
    return `<div class="qm-tools"><button class="qm-tool-btn" type="button" data-model-act="add-open">${icon("plus", "xs")}<span>Добавить модель…</span></button>${resetHtml}</div>`;
  }
  return `<div class="qm-tools is-adding">
      <div class="qm-add-row">
        <input class="qm-add-input" type="text" maxlength="${MAX_MODEL_ID_LEN}" value="${escapeHtml(form.value)}" placeholder="id модели, например vendor/model" aria-label="Id модели" spellcheck="false" autocomplete="off">
        <button class="btn btn-secondary btn-xs" type="button" data-model-act="add-confirm">Добавить</button>
        <button class="qm-act" type="button" data-model-act="add-cancel" title="Отмена" aria-label="Отмена">${icon("close", "sm")}</button>
      </div>
      <div class="qm-add-hint" aria-live="polite"></div>
    </div>`;
}

function buildModelSectionHtml(title, rowsHtml) {
  return `<div class="qm-section-head">${escapeHtml(title)}</div>${rowsHtml}`;
}

/**
 * Список моделей с группами «Закреплённые» / «Все модели».
 * list — каталог провайдера (без фильтрации), prefs — { pinned, hidden } этого провайдера.
 * opts.listKind ("quick" | "settings") включает действия на строках и строку инструментов.
 */
export function buildModelListHtml(list, pdef, selectedId, attrName, query, cap, prefs = null, opts = {}) {
  const items = Array.isArray(list) ? list : [];
  const listKind = opts.listKind || "";
  const rowOpts = { actions: Boolean(listKind) };
  const groups = applyModelPrefs(items, prefs, query, Boolean(pdef && pdef.is_local));
  const hasPrefs = !isEmptyProviderPrefs(sanitizeProviderPrefs(prefs));
  const toolsHtml = listKind && !query ? buildModelToolsHtml(listKind, hasPrefs) : "";
  if (query) {
    return buildModelRowsHtml(groups.all.slice(0, cap), pdef, selectedId, attrName, rowOpts);
  }
  const sections = [];
  if (groups.pinned.length) {
    sections.push(buildModelSectionHtml("Закреплённые", buildModelRowsHtml(groups.pinned, pdef, selectedId, attrName, rowOpts)));
  }
  const restHtml = buildModelRowsHtml(groups.all.slice(0, cap), pdef, selectedId, attrName, rowOpts);
  if (!sections.length) {
    return toolsHtml + restHtml;
  }
  if (groups.all.length) sections.push(buildModelSectionHtml("Все модели", restHtml));
  return toolsHtml + sections.join(`<div class="qm-section-divider" role="separator"></div>`);
}

/** Есть ли что показать: каталог или закреплённые «свои» модели. */
function modelListHasRows(items, prefs, query, isLocal) {
  const g = applyModelPrefs(items, prefs, query, isLocal);
  return g.pinned.length + g.all.length > 0;
}

function modelListContext(listKind) {
  if (listKind === "settings") {
    const pid = String(state.editingProvider || "local").toLowerCase();
    const d = getEditingProviderDraft(pid);
    return {
      pid,
      items: Array.isArray(d.models_cache) ? d.models_cache : [],
      rerender: renderSettingsModelOptions,
      rawQuery: String(state.settingsModelQuery || "").trim(),
    };
  }
  const pid = String(state.quickProvider || (state.settings && state.settings.active_provider) || "local").toLowerCase();
  const slot = getProviderSlot(pid);
  return {
    pid,
    items: Array.isArray(slot.models_cache) ? slot.models_cache : [],
    rerender: renderModelSwitcher,
    rawQuery: String(state.quickModelQuery || "").trim(),
  };
}

function rerenderModelLists() {
  if (state.quickSwitcherOpen) renderModelSwitcher();
  if (state.settingsModelDropdownOpen) renderSettingsModelOptions();
}

// Сохраняет выбор пользователя по одному провайдеру (сразу, без кнопки «Сохранить»).
async function persistModelPrefs(pid, nextPrefs) {
  const clean = sanitizeProviderPrefs(nextPrefs);
  const empty = isEmptyProviderPrefs(clean);
  const prev = (state.settings && state.settings.model_prefs) || {};
  const all = { ...prev };
  if (empty) delete all[pid];
  else all[pid] = clean;
  if (state.settings) state.settings.model_prefs = all;
  rerenderModelLists();
  if (!api() || !api().save_settings) return;
  const res = await api().save_settings({ model_prefs: { [pid]: empty ? null : clean } });
  if (res && res.ok && res.settings) {
    state.settings.model_prefs = res.settings.model_prefs || {};
  } else {
    state.settings.model_prefs = prev;
    showToast((res && res.message) || "Не удалось сохранить список моделей", "warn");
  }
  rerenderModelLists();
}

async function resetModelPrefs(pid) {
  const prev = (state.settings && state.settings.model_prefs) || {};
  if (state.settings) {
    const all = { ...prev };
    delete all[pid];
    state.settings.model_prefs = all;
  }
  rerenderModelLists();
  if (!api()) return;
  const res = api().reset_model_prefs
    ? await api().reset_model_prefs(pid)
    : await api().save_settings({ model_prefs: { [pid]: null } });
  if (res && res.ok && res.settings) {
    state.settings.model_prefs = res.settings.model_prefs || {};
    showToast("Закреплённые модели сброшены", "ok");
  } else {
    state.settings.model_prefs = prev;
    showToast((res && res.message) || "Не удалось сбросить список моделей", "warn");
  }
  rerenderModelLists();
}

function updateModelAddHint(root, listKind) {
  const ctx = modelListContext(listKind);
  const input = root.querySelector(".qm-add-input");
  const hint = root.querySelector(".qm-add-hint");
  if (!input || !hint) return null;
  const check = validateCustomModelId(input.value, ctx.items, getProviderPrefs(state.settings, ctx.pid));
  hint.textContent = check.message || "";
  hint.classList.toggle("is-warn", check.level === "warn");
  hint.classList.toggle("is-error", check.level === "error");
  return check;
}

function focusModelAddInput(listEl) {
  setTimeout(() => {
    const input = listEl && listEl.querySelector(".qm-add-input");
    if (input) {
      input.focus();
      const len = input.value.length;
      try { input.setSelectionRange(len, len); } catch (_e) { /* не текстовое поле */ }
    }
  }, 0);
}

function confirmModelAdd(listEl, listKind) {
  const ctx = modelListContext(listKind);
  const form = modelAddForm[listKind];
  const input = listEl.querySelector(".qm-add-input");
  if (input) form.value = input.value;
  const prefs = getProviderPrefs(state.settings, ctx.pid);
  const check = validateCustomModelId(form.value, ctx.items, prefs);
  if (!check.ok) {
    updateModelAddHint(listEl, listKind);
    if (input) input.focus();
    return;
  }
  form.open = false;
  form.value = "";
  persistModelPrefs(ctx.pid, prefsWithPinned(prefs, check.id, true));
  showToast(check.level === "warn" ? `Модель добавлена: ${check.id}. Её нет в списке провайдера` : `Модель закреплена: ${check.id}`, check.level === "warn" ? "warn" : "ok");
}

function handleModelPrefsAction(listEl, listKind, btn) {
  const act = btn.dataset.modelAct || "";
  const mid = btn.dataset.modelId || "";
  const ctx = modelListContext(listKind);
  const prefs = getProviderPrefs(state.settings, ctx.pid);
  const form = modelAddForm[listKind];
  if (act === "pin") {
    if (prefs.pinned.length >= MAX_IDS_PER_PROVIDER) {
      showToast(`Закрепить можно не более ${MAX_IDS_PER_PROVIDER} моделей`, "warn");
      return;
    }
    persistModelPrefs(ctx.pid, prefsWithPinned(prefs, mid, true));
  } else if (act === "unpin") {
    persistModelPrefs(ctx.pid, prefsWithPinned(prefs, mid, false));
  } else if (act === "reset") {
    resetModelPrefs(ctx.pid);
  } else if (act === "add-open" || act === "add-query") {
    form.open = true;
    form.value = act === "add-query" ? ctx.rawQuery : "";
    if (act === "add-query") {
      if (listKind === "settings") state.settingsModelQuery = "";
      else state.quickModelQuery = "";
      const searchEl = $(listKind === "settings" ? "set-model-search" : "quick-model-search");
      if (searchEl) searchEl.value = "";
    }
    ctx.rerender();
    updateModelAddHint(listEl, listKind);
    focusModelAddInput(listEl);
  } else if (act === "add-cancel") {
    form.open = false;
    form.value = "";
    ctx.rerender();
  } else if (act === "add-confirm") {
    confirmModelAdd(listEl, listKind);
  }
}

// Делегированные обработчики на контейнере списка (вешаются один раз на элемент).
function ensureModelPrefsBinding(listEl, listKind) {
  if (!listEl || listEl.dataset.modelPrefsBound === "1") return;
  listEl.dataset.modelPrefsBound = "1";
  listEl.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-model-act]");
    if (!btn || !listEl.contains(btn)) return;
    e.preventDefault();
    handleModelPrefsAction(listEl, listKind, btn);
  });
  listEl.addEventListener("input", (e) => {
    if (!e.target.classList || !e.target.classList.contains("qm-add-input")) return;
    modelAddForm[listKind].value = e.target.value;
    updateModelAddHint(listEl, listKind);
  });
  listEl.addEventListener("keydown", (e) => {
    if (!e.target.classList || !e.target.classList.contains("qm-add-input")) return;
    if (e.key === "Enter") {
      e.preventDefault();
      confirmModelAdd(listEl, listKind);
    } else if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      modelAddForm[listKind].open = false;
      modelAddForm[listKind].value = "";
      modelListContext(listKind).rerender();
    }
  });
}

function buildModelEmptyHtml(message, rawQuery) {
  const addHtml = rawQuery && rawQuery.length <= MAX_MODEL_ID_LEN
    ? `<button class="qm-tool-btn qm-empty-add" type="button" data-model-act="add-query">${icon("plus", "xs")}<span>Добавить «${escapeHtml(rawQuery)}» как свою модель</span></button>`
    : "";
  return `<div class="qm-empty">${escapeHtml(message)}${addHtml}</div>`;
}

export function renderModelSwitcher() {
  const pop = $("model-switcher-popover");
  const tabsEl = $("quick-provider-tabs");
  const listEl = $("quick-model-list");
  const searchEl = $("quick-model-search");
  if (!pop || !tabsEl || !listEl) return;

  const defs = getProviderDefs();
  const curQ = String(state.quickProvider || state.settings.active_provider || "local").toLowerCase();
  tabsEl.innerHTML = defs.map((p) => {
    const slot = getProviderSlot(p.id);
    const ready = p.is_local ? (slot.models_cache || []).length > 0 : Boolean(slot.api_key);
    const shortLbl = p.id === "google" ? "Google" : (p.id === "custom" ? "Свой" : p.label);
    return `<button class="qm-prov-btn ${p.id === curQ ? "is-active" : ""} ${ready ? "has-creds" : ""}" type="button" data-qm-provider="${escapeHtml(p.id)}" title="${escapeHtml(p.title)}">
      <span class="qm-prov-dot" aria-hidden="true"></span>
      <span>${escapeHtml(shortLbl)}</span>
    </button>`;
  }).join("");

  if (searchEl && document.activeElement !== searchEl) {
    searchEl.value = state.quickModelQuery || "";
  }

  const pdef = getProviderDef(curQ);
  const slot = getProviderSlot(curQ);
  const activePid = String((state.settings && state.settings.active_provider) || "local").toLowerCase();
  const activeModel = activePid === curQ ? (state.settings.model || slot.model || "") : (slot.model || "");
  const rawModels = Array.isArray(slot.models_cache) ? slot.models_cache : [];
  const rawQuery = String(state.quickModelQuery || "").trim();
  const query = rawQuery.toLowerCase();
  const prefs = getProviderPrefs(state.settings, curQ);
  ensureModelPrefsBinding(listEl, "quick");

  if (!modelListHasRows(rawModels, prefs, query, Boolean(pdef.is_local))) {
    let emptyMsg = "Список моделей пока пуст. Нажмите «Обновить» выше.";
    if (!rawModels.length && pdef.requires_key && !slot.api_key) {
      emptyMsg = `Сначала добавьте API-ключ для «${pdef.title}» в настройках.`;
    } else if (query) {
      emptyMsg = "По запросу ничего не найдено.";
    }
    const toolsHtml = query ? "" : buildModelToolsHtml("quick", !isEmptyProviderPrefs(prefs));
    listEl.innerHTML = toolsHtml + buildModelEmptyHtml(emptyMsg, query ? rawQuery : "");
    return;
  }

  listEl.innerHTML = buildModelListHtml(
    rawModels,
    pdef,
    activePid === curQ ? activeModel : "",
    "data-qm-model",
    query,
    100,
    prefs,
    { listKind: "quick" }
  );
}

export function toggleModelSwitcher(forceOpen = null) {
  const pop = $("model-switcher-popover");
  const pill = $("header-ai-pill");
  if (!pop || !pill) return;
  const next = forceOpen !== null ? Boolean(forceOpen) : !state.quickSwitcherOpen;
  state.quickSwitcherOpen = next;
  pop.classList.toggle("hidden", !next);
  pill.setAttribute("aria-expanded", String(next));
  if (next) {
    state.quickProvider = String((state.settings && state.settings.active_provider) || "local").toLowerCase();
    modelAddForm.quick = { open: false, value: "" };
    renderModelSwitcher();
    if ($("quick-model-search")) {
      setTimeout(() => $("quick-model-search") && $("quick-model-search").focus(), 20);
    }
  }
}

// Рендер очереди (обложка или инициалы + короткие человеческие статусы)

export function setSettingsTab(tabId) {
  const valid = ["providers", "proofread", "dictionary", "library", "advanced"];
  const clean = valid.includes(tabId) ? tabId : "providers";
  state.settingsTab = clean;
  toggleSettingsModelDropdown(false);
  // F8: при смене вкладки содержимое открывается с начала, а не с прежней прокруткой.
  const settingsContent = document.querySelector("#modal-settings .settings-content");
  if (settingsContent) settingsContent.scrollTop = 0;
  if ($("settings-tabs")) {
    $("settings-tabs").querySelectorAll("[data-settings-tab]").forEach((btn) => {
      const active = btn.dataset.settingsTab === clean;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", String(active));
    });
  }
  valid.forEach((id) => {
    const panel = $(`settings-panel-${id}`);
    if (panel) panel.classList.toggle("hidden", id !== clean);
  });
  syncSettingsNavIndicator();
}

// Единый скользящий индикатор активной вкладки (transform через --ind-y).
// instant — без анимации (первое позиционирование при открытии окна).
function syncSettingsNavIndicator(instant = false) {
  const nav = $("settings-tabs");
  const ind = $("settings-nav-indicator");
  if (!nav || !ind) return;
  const active = nav.querySelector(".settings-nav-btn.is-active");
  if (!active) return;
  if (instant) ind.classList.add("is-instant");
  ind.style.setProperty("--ind-y", `${active.offsetTop}px`);
  ind.style.height = `${active.offsetHeight}px`;
  if (instant) {
    void ind.offsetWidth;
    ind.classList.remove("is-instant");
  }
}

export function flushCurrentProviderDraft() {
  const pid = String(state.editingProvider || "local").toLowerCase();
  const base = getProviderSlot(pid);
  state.draftProviders[pid] = {
    ...base,
    ...(state.draftProviders[pid] || {}),
    base_url: $("set-url") ? $("set-url").value.trim() : base.base_url,
    api_key: $("set-key") ? $("set-key").value.trim() : base.api_key,
    model: $("set-model") && $("set-model").value ? $("set-model").value : (base.model || ""),
  };
}

export function getEditingProviderDraft(pid) {
  const clean = String(pid || state.editingProvider || "local").toLowerCase();
  return {
    ...getProviderSlot(clean),
    ...(state.draftProviders[clean] || {}),
  };
}

// Короткие подписи карточек провайдеров и подсказки к ключу: одна строка, без перечислений.
const PROVIDER_BLURB = {
  local: "На вашем компьютере",
  openrouter: "Один ключ, сотни моделей",
  google: "Напрямую от Google",
  custom: "Любой совместимый сервер",
};
const KEY_HINT_SHORT = {
  local: "Для локального сервера ключ не нужен",
  openrouter: "Ключ с openrouter.ai/keys",
  google: "Ключ из aistudio.google.com/apikey",
  custom: "Ключ вашего сервиса",
};

export function renderProviderSelector() {
  const host = $("provider-selector");
  if (!host) return;
  const defs = getProviderDefs();
  const activePid = String(state.editingProvider || "local").toLowerCase();
  host.innerHTML = defs.map((p) => {
    const d = getEditingProviderDraft(p.id);
    const isAct = p.id === activePid;
    const count = (d.models_cache || []).length;
    // Статус — только точка; расшифровка в подсказке, чтобы карточка не шумела.
    let status = "Не настроен";
    let ready = false;
    if (p.is_local) {
      status = count ? `Моделей: ${count}` : "Локальный сервер";
      ready = count > 0;
    } else if (d.api_key) {
      status = count ? `Готов · моделей: ${count}` : "Ключ задан";
      ready = true;
    }
    const blurb = PROVIDER_BLURB[p.id] || p.description || "";
    return `
      <button class="provider-card ${isAct ? "is-active" : ""}" type="button" role="radio" aria-checked="${String(isAct)}" data-provider-id="${escapeHtml(p.id)}" title="${escapeHtml(`${p.label} · ${status}`)}">
        <span class="provider-card-top">
          <span class="provider-card-title">${escapeHtml(p.label)}</span>
          <span class="provider-card-dot ${ready ? "is-ready" : ""}" aria-label="${escapeHtml(status)}"></span>
        </span>
        <span class="provider-card-desc">${escapeHtml(blurb)}</span>
      </button>
    `;
  }).join("");
}

function formatEndpointRate(value) {
  if (value == null || value === "") return "";
  const n = Number(value);
  if (!Number.isFinite(n)) return "";
  if (n === 0) return "0";
  if (n >= 1) return n.toFixed(2).replace(/0+$/, "").replace(/\.$/, "");
  if (n >= 0.01) return n.toFixed(4).replace(/0+$/, "").replace(/\.$/, "");
  return n.toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
}

export function formatProviderOptionLabel(ep) {
  if (!ep || typeof ep !== "object") return "";
  const name = String(ep.provider_name || ep.tag || "Провайдер");
  if (ep.is_free) return `${name} · Бесплатно`;
  const pr = ep.pricing || {};
  const parts = [];
  const inRate = formatEndpointRate(pr.prompt_per_1m);
  const outRate = formatEndpointRate(pr.completion_per_1m);
  if (inRate !== "") parts.push(`Вх $${inRate}`);
  if (outRate !== "") parts.push(`Вых $${outRate}`);
  const cacheRate = formatEndpointRate(pr.cache_read_per_1m);
  let line = parts.length ? `${name} · ${parts.join(" · ")}` : name;
  if (cacheRate !== "") line += ` · Кэш $${cacheRate}`;
  if (parts.length || cacheRate !== "") line += " / 1M";
  return line;
}

export function formatProviderSummary(ep) {
  if (!ep || typeof ep !== "object") return "Тариф выбирает OpenRouter";
  if (ep.is_free) return "Бесплатный тариф · $0.00 / 1M";
  const pr = ep.pricing || {};
  const parts = [];
  const inRate = formatEndpointRate(pr.prompt_per_1m);
  const outRate = formatEndpointRate(pr.completion_per_1m);
  if (inRate !== "") parts.push(`вход $${inRate}`);
  if (outRate !== "") parts.push(`выход $${outRate}`);
  const cacheRate = formatEndpointRate(pr.cache_read_per_1m);
  if (cacheRate !== "") parts.push(`кэш $${cacheRate}`);
  if (!parts.length) return "Тариф выбирает OpenRouter";
  return `Тариф провайдера: ${parts.join(" · ")} за 1M токенов`;
}

function getOpenRouterContext() {
  const pid = String(state.editingProvider || "local").toLowerCase();
  const sel = $("set-model");
  const model = sel ? String(sel.value || "").trim() : "";
  return { pid, model };
}

function ensureOpenRouterProviderMatches(model, endpoints) {
  const picked = pickProviderTag(endpoints, state.openrouterProvider);
  if (picked.reset) {
    state.openrouterProvider = "";
    state.openrouterProviderName = "";
    if (state.settings) {
      state.settings.openrouter_provider = "";
      state.settings.openrouter_provider_name = "";
    }
    return true;
  }
  if (picked.tag) {
    state.openrouterProviderName = picked.name;
    if (state.settings) state.settings.openrouter_provider_name = picked.name;
  } else {
    state.openrouterProviderName = "";
  }
  void model;
  return false;
}

export function renderOpenRouterProviderBlock() {
  const block = $("set-or-provider-block");
  if (!block) return;
  const { pid, model } = getOpenRouterContext();
  const visible = pid === "openrouter" && Boolean(model);
  block.classList.toggle("hidden", !visible);
  if (!visible) return;

  const select = $("set-or-provider");
  const summary = $("set-or-provider-summary");
  const fallback = $("set-or-allow-fallbacks");
  const refreshBtn = $("btn-refresh-or-providers");
  const loading = Boolean(state.openrouterEndpointsLoading) && state.openrouterEndpointsModel === model;
  const cached = state.openrouterEndpointsCache && state.openrouterEndpointsCache[model];
  const endpoints = (state.openrouterEndpointsModel === model && Array.isArray(state.openrouterEndpoints))
    ? state.openrouterEndpoints
    : (Array.isArray(cached) ? cached : []);

  if (fallback) fallback.checked = Boolean(state.openrouterAllowFallbacks);
  if (refreshBtn) {
    refreshBtn.disabled = loading;
    refreshBtn.classList.toggle("is-spin", loading);
  }

  if (select) {
    const current = String(state.openrouterProvider || "").trim().toLowerCase();
    const options = ['<option value="">Авто (выбор OpenRouter)</option>'];
    if (loading) {
      options.push('<option value="" disabled>Загружаю провайдеров…</option>');
    } else {
      for (const ep of endpoints) {
        const tag = String(ep.tag || "").toLowerCase();
        options.push(`<option value="${escapeHtml(tag)}">${escapeHtml(formatProviderOptionLabel(ep))}</option>`);
      }
    }
    select.innerHTML = options.join("");
    const exists = !current || endpoints.some((ep) => String(ep.tag || "").toLowerCase() === current);
    select.value = exists ? current : "";
    select.disabled = loading;
  }

  if (summary) {
    summary.classList.remove("is-muted", "hidden");
    summary.title = "";
    if (loading) {
      summary.textContent = "Загружаю провайдеров…";
      summary.classList.add("is-muted");
    } else if (state.openrouterEndpointsError && state.openrouterEndpointsModel === model) {
      summary.textContent = "Не удалось загрузить провайдеров — выбран «Авто»";
      summary.classList.add("is-muted");
      summary.title = state.openrouterEndpointsError;
    } else if (!state.openrouterProvider) {
      summary.textContent = "Тариф выбирает OpenRouter";
      summary.classList.add("is-muted");
    } else {
      const ep = endpoints.find((x) => String(x.tag || "").toLowerCase() === String(state.openrouterProvider).toLowerCase());
      if (ep) {
        // Цены уже видны в выбранном пункте селектора — не дублируем строку под ним.
        summary.textContent = "";
        summary.title = formatProviderOptionLabel(ep);
        summary.classList.add("hidden");
      } else {
        summary.textContent = "Тариф выбирает OpenRouter";
        summary.classList.add("is-muted");
      }
    }
  }
}

export async function persistOpenRouterSettings({ silent = false } = {}) {
  const tag = String(state.openrouterProvider || "").trim().toLowerCase();
  const endpoints = Array.isArray(state.openrouterEndpoints) ? state.openrouterEndpoints : [];
  const ep = tag ? endpoints.find((x) => String(x.tag || "").toLowerCase() === tag) : null;
  const name = tag ? String((ep && ep.provider_name) || state.openrouterProviderName || "") : "";
  state.openrouterProvider = tag;
  state.openrouterProviderName = name;
  state.openrouterAllowFallbacks = Boolean(state.openrouterAllowFallbacks);
  if (state.settings) {
    state.settings.openrouter_provider = tag;
    state.settings.openrouter_provider_name = name;
    state.settings.openrouter_allow_fallbacks = state.openrouterAllowFallbacks;
  }
  renderHeaderAiStatus();
  if (!api() || !api().save_settings) return;
  try {
    const res = await api().save_settings({
      openrouter_provider: tag,
      openrouter_provider_name: name,
      openrouter_allow_fallbacks: state.openrouterAllowFallbacks,
    });
    if (res && res.ok && res.settings) state.settings = res.settings;
    refreshCostEstimate();
  } catch (_e) {
    if (!silent) showToast("Не удалось сохранить выбор провайдера", "warn");
  }
}

export function setOpenRouterProvider(tag) {
  state.openrouterProvider = String(tag || "").trim().toLowerCase();
  const ep = (state.openrouterEndpoints || []).find((x) => String(x.tag || "").toLowerCase() === state.openrouterProvider);
  state.openrouterProviderName = ep ? String(ep.provider_name || "") : "";
  renderOpenRouterProviderBlock();
  persistOpenRouterSettings();
}

export function setOpenRouterAllowFallbacks(checked) {
  state.openrouterAllowFallbacks = Boolean(checked);
  renderOpenRouterProviderBlock();
  persistOpenRouterSettings();
}

export async function refreshOpenRouterProviders() {
  const { pid, model } = getOpenRouterContext();
  if (pid !== "openrouter" || !model) return;
  await loadOpenRouterEndpoints(model, true);
}

export async function loadOpenRouterEndpoints(modelId, forceRefresh = false) {
  const model = String(modelId || "").trim();
  if (!model || !api() || !api().fetchOpenRouterEndpoints) return;

  if (!forceRefresh && state.openrouterEndpointsCache && Array.isArray(state.openrouterEndpointsCache[model])) {
    state.openrouterEndpoints = state.openrouterEndpointsCache[model].slice();
    state.openrouterEndpointsModel = model;
    state.openrouterEndpointsLoading = false;
    state.openrouterEndpointsError = "";
    const reset = ensureOpenRouterProviderMatches(model, state.openrouterEndpoints);
    renderOpenRouterProviderBlock();
    if (reset) await persistOpenRouterSettings({ silent: true });
    return;
  }
  if (state.openrouterEndpointsLoading && state.openrouterEndpointsModel === model && !forceRefresh) return;

  state.openrouterEndpointsLoading = true;
  state.openrouterEndpointsModel = model;
  state.openrouterEndpointsError = "";
  renderOpenRouterProviderBlock();

  let res = null;
  try {
    res = await api().fetchOpenRouterEndpoints(model, Boolean(forceRefresh));
  } catch (_e) {
    res = { ok: false, message: "Нет связи с приложением. Попробуйте ещё раз." };
  }
  if (state.openrouterEndpointsModel !== model) return;

  state.openrouterEndpointsLoading = false;
  if (res && res.ok && Array.isArray(res.endpoints)) {
    state.openrouterEndpointsCache[model] = res.endpoints.slice();
    state.openrouterEndpoints = res.endpoints.slice();
    state.openrouterEndpointsError = "";
    const reset = ensureOpenRouterProviderMatches(model, res.endpoints);
    renderOpenRouterProviderBlock();
    if (reset) await persistOpenRouterSettings({ silent: true });
  } else {
    state.openrouterEndpoints = [];
    state.openrouterEndpointsError = (res && res.message) || "Не удалось загрузить список провайдеров";
    const reset = ensureOpenRouterProviderMatches(model, []);
    renderOpenRouterProviderBlock();
    if (reset) await persistOpenRouterSettings({ silent: true });
  }
}

function syncOpenRouterProviderUi() {
  const { pid, model } = getOpenRouterContext();
  if (pid === "openrouter" && model) {
    loadOpenRouterEndpoints(model, false);
  } else {
    state.openrouterEndpointsLoading = false;
    renderOpenRouterProviderBlock();
  }
}

export function renderSettingsModelPrice() {
  const bar = $("set-model-price");
  const sel = $("set-model");
  const pid = String(state.editingProvider || "local").toLowerCase();
  const mid = sel ? (sel.value || "") : "";
  const pdef = getProviderDef(pid);
  const d = getEditingProviderDraft(pid);
  const trigName = $("set-model-trigger-name");
  const trigRate = $("set-model-trigger-rate");
  if (trigName) {
    trigName.textContent = mid || "— выберите или загрузите модель —";
    trigName.title = mid;
  }
  if (trigRate) {
    const metaItem = (Array.isArray(d.models_cache) ? d.models_cache : []).find((m) => m.id === mid) || { id: mid };
    const prTag = mid ? formatCompactPriceTag(metaItem, pdef.is_local) : { text: "", free: false };
    trigRate.textContent = prTag.text || "";
    trigRate.classList.toggle("hidden", !prTag.text);
  }
  if (!bar) return;
  // Цена уже видна справа в поле модели — второй раз её не повторяем.
  const rateShown = Boolean(trigRate && trigRate.textContent);
  bar.classList.toggle("hidden", rateShown);
  if (rateShown) {
    bar.textContent = "";
    return;
  }
  if (!mid) {
    bar.textContent = "Загрузите список моделей, чтобы увидеть тариф";
    return;
  }
  const pricing = resolveClientPricing(pid, mid);
  bar.textContent = formatPriceRateRu(pricing);
}

export function positionSettingsModelDropdown() {
  const trig = $("set-model-trigger");
  const dd = $("set-model-dropdown");
  if (!trig || !dd || dd.classList.contains("hidden")) return;
  const rect = trig.getBoundingClientRect();
  const spaceBelow = window.innerHeight - rect.bottom - 14;
  const ddH = Math.min(260, dd.scrollHeight || 240);
  const openUp = spaceBelow < 170 && rect.top > spaceBelow;
  const width = Math.min(Math.max(240, rect.width), window.innerWidth - 16);
  const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8));
  const top = openUp
    ? Math.max(8, rect.top - ddH - 4)
    : Math.min(window.innerHeight - ddH - 8, rect.bottom + 4);
  // У окна настроек есть transform (анимация появления): position:fixed тогда считается
  // от окна, а не от экрана, и список уезжал вправо. Узнаём реальное начало координат.
  dd.style.width = `${width}px`;
  dd.style.left = "0px";
  dd.style.top = "0px";
  const origin = dd.getBoundingClientRect();
  dd.style.left = `${left - origin.left}px`;
  dd.style.top = `${top - origin.top}px`;
}

export function toggleSettingsModelDropdown(forceOpen = null) {
  const trig = $("set-model-trigger");
  const dd = $("set-model-dropdown");
  if (!trig || !dd) return;
  const next = forceOpen !== null ? Boolean(forceOpen) : !state.settingsModelDropdownOpen;
  state.settingsModelDropdownOpen = next;
  dd.classList.toggle("hidden", !next);
  trig.setAttribute("aria-expanded", String(next));
  if (next) {
    modelAddForm.settings = { open: false, value: "" };
    renderSettingsModelOptions();
    positionSettingsModelDropdown();
    if ($("set-model-search")) {
      setTimeout(() => $("set-model-search") && $("set-model-search").focus(), 20);
    }
  }
}

export function selectSettingsModel(modelId) {
  const sel = $("set-model");
  if (sel) sel.value = modelId || "";
  const pid = String(state.editingProvider || "local").toLowerCase();
  state.draftProviders[pid] = {
    ...getProviderSlot(pid),
    ...(state.draftProviders[pid] || {}),
    model: modelId || "",
  };
  renderSettingsModelPrice();
  renderSettingsModelOptions();
  toggleSettingsModelDropdown(false);
  syncOpenRouterProviderUi();
}

export function renderSettingsModelOptions() {
  const sel = $("set-model");
  const listEl = $("set-model-list");
  const pid = String(state.editingProvider || "local").toLowerCase();
  const d = getEditingProviderDraft(pid);
  const cache = Array.isArray(d.models_cache) ? d.models_cache : [];
  const rawQuery = String(state.settingsModelQuery || "").trim();
  const query = rawQuery.toLowerCase();
  const prefs = getProviderPrefs(state.settings, pid);
  const pdef = getProviderDef(pid);
  let list = cache.slice();
  if (query) {
    list = list.filter((m) => (`${m.id || ""} ${m.name || ""}`).toLowerCase().includes(query));
  }
  const selectedId = d.model || "";
  // Выбранная «своя» закреплённая модель уже есть в группе «Закреплённые» — не дублируем.
  const selectedPinned = Boolean(selectedId) && prefs.pinned.includes(selectedId);
  if (selectedId && !query && !selectedPinned && !list.some((m) => m.id === selectedId)) {
    list.unshift({ id: selectedId, name: selectedId });
  }
  const effSel = (selectedId && (selectedPinned || list.some((m) => m.id === selectedId)))
    ? selectedId
    : (list[0] ? list[0].id : (prefs.pinned[0] || selectedId || ""));
  if (sel) sel.value = effSel;

  if (listEl) {
    ensureModelPrefsBinding(listEl, "settings");
    // Поиск выполняет buildModelListHtml (вместе со «своими» закреплёнными моделями).
    const source = query ? cache : list;
    if (!modelListHasRows(source, prefs, query, Boolean(pdef.is_local))) {
      const msg = query ? "По запросу модели не найдены." : "Список пуст — нажмите кнопку обновления справа.";
      const toolsHtml = query ? "" : buildModelToolsHtml("settings", !isEmptyProviderPrefs(prefs));
      listEl.innerHTML = toolsHtml + buildModelEmptyHtml(msg, query ? rawQuery : "");
    } else {
      listEl.innerHTML = buildModelListHtml(source, pdef, effSel, "data-set-model", query, 300, prefs, { listKind: "settings" });
    }
  }
  renderSettingsModelPrice();
  if (state.settingsModelDropdownOpen) positionSettingsModelDropdown();
}

export function syncCustomDictHiddenField() {
  if ($("set-custom-dict")) {
    $("set-custom-dict").value = (state.settingsCustomDictTerms || []).join(", ");
  }
}

export function renderCustomDictTags() {
  const box = $("set-custom-dict-tags");
  const clrBtn = $("btn-dict-custom-clear");
  const terms = Array.isArray(state.settingsCustomDictTerms) ? state.settingsCustomDictTerms : [];
  syncCustomDictHiddenField();
  if (clrBtn) clrBtn.classList.toggle("hidden", terms.length === 0);
  if (!box) return;
  if (!terms.length) {
    box.innerHTML = '<span class="field-hint">Пока не добавлено ни одного слова.</span>';
    return;
  }
  box.innerHTML = terms.map((w, idx) => `
    <span class="dict-tag">
      <span>${escapeHtml(w)}</span>
      <button class="dict-tag-rm" type="button" data-dict-rm="${idx}" aria-label="Удалить слово ${escapeHtml(w)}" title="Удалить">${icon("close", "xs")}</button>
    </span>
  `).join("");
}

export function addCustomDictTerms(rawStr) {
  const pieces = String(rawStr || "").split(/[,;\n\r]+/).map((s) => s.trim()).filter(Boolean);
  if (!pieces.length) return;
  const cur = Array.isArray(state.settingsCustomDictTerms) ? state.settingsCustomDictTerms.slice() : [];
  const seen = new Set(cur.map((x) => x.toLowerCase()));
  let added = 0;
  for (const p of pieces) {
    if (!seen.has(p.toLowerCase())) {
      seen.add(p.toLowerCase());
      cur.push(p);
      added += 1;
    }
  }
  state.settingsCustomDictTerms = cur;
  renderCustomDictTags();
  if ($("set-dict-add-input")) $("set-dict-add-input").value = "";
  if (!added && pieces.length) showToast("Слово уже есть в словаре", "info");
}

export function renderAutoDictPills() {
  const autoBox = $("set-dict-auto");
  const cntEl = $("set-dict-auto-count");
  const resetBtn = $("btn-dict-auto-reset");
  const rawNames = Array.isArray(state.settingsDictAutoNames) ? state.settingsDictAutoNames : [];
  const dedup = [];
  const seen = new Set();
  for (const n of rawNames) {
    const clean = String(n || "").trim();
    const key = clean.toLowerCase();
    if (clean && !seen.has(key)) {
      seen.add(key);
      dedup.push(clean);
    }
  }
  const q = String(state.settingsDictAutoQuery || "").trim().toLowerCase();
  const filtered = q ? dedup.filter((n) => n.toLowerCase().includes(q)) : dedup;
  if (cntEl) cntEl.textContent = q ? `${filtered.length}/${dedup.length}` : String(dedup.length);
  if (resetBtn) resetBtn.classList.toggle("hidden", !q);
  if (!autoBox) return;
  if (!dedup.length) {
    autoBox.innerHTML = '<span class="field-hint">Имена из открытой книги определяются автоматически после загрузки.</span>';
    return;
  }
  if (!filtered.length) {
    autoBox.innerHTML = '<span class="field-hint">По запросу совпадений нет.</span>';
    return;
  }
  autoBox.innerHTML = filtered
    .map((n) => `<span class="dict-pill dict-pill-auto" title="Защищено автоматически по тексту книги">
      <span class="dict-pill-text">${escapeHtml(n)}</span>
      <button class="dict-pill-rm" type="button" data-auto-rm="${escapeHtml(n)}" aria-label="Убрать термин ${escapeHtml(n)}" title="Убрать термин из автословаря">${icon("close", "xs")}</button>
    </span>`)
    .join("");
}

export async function excludeAutoDictTerm(term) {
  const clean = String(term || "").trim();
  if (!clean) return;
  if (!api() || !api().exclude_book_auto_term) return;
  let res = null;
  try {
    res = await api().exclude_book_auto_term(clean, state.activeId || "");
  } catch (_e) {
    res = null;
  }
  if (!res || !res.ok) {
    showToast((res && res.message) || "Не удалось убрать термин", "warn");
    return;
  }
  state.settingsDictAutoNames = Array.isArray(res.auto_names) ? res.auto_names : [];
  if (Array.isArray(res.excluded_auto_terms)) {
    state.settingsDictExcludedTerms = res.excluded_auto_terms;
  }
  if (Array.isArray(res.custom_terms)) {
    state.settingsCustomDictTerms = res.custom_terms.map((x) => String(x || "").trim()).filter(Boolean);
    renderCustomDictTags();
  }
  renderAutoDictPills();
}

export function selectSettingsProvider(pid, flushPrev = true) {
  if (flushPrev && $("set-url") && $("set-key")) {
    flushCurrentProviderDraft();
  }
  const clean = String(pid || "local").toLowerCase();
  state.editingProvider = clean;
  toggleSettingsModelDropdown(false);
  const pdef = getProviderDef(clean);
  const d = getEditingProviderDraft(clean);

  renderProviderSelector();
  if ($("settings-local-presets-wrap")) {
    $("settings-local-presets-wrap").classList.toggle("hidden", clean !== "local");
  }
  if ($("set-url")) {
    $("set-url").value = d.base_url || pdef.default_url || "";
    $("set-url").placeholder = pdef.default_url || "";
  }
  if ($("set-key")) {
    $("set-key").value = d.api_key || "";
    $("set-key").placeholder = pdef.key_placeholder || "Вставьте ключ API";
    $("set-key").type = state.keyVisible ? "text" : "password";
  }
  if ($("set-key-hint")) {
    $("set-key-hint").textContent = KEY_HINT_SHORT[clean] || pdef.key_hint || "Ключ хранится отдельно для каждого провайдера";
  }
  state.settingsModelQuery = "";
  if ($("set-model-search")) $("set-model-search").value = "";
  renderSettingsModelOptions();
  syncOpenRouterProviderUi();

  const normUrl = (u) => String(u || "").replace(/\/+$/, "").toLowerCase();
  const presetsEl = $("settings-presets");
  if (presetsEl) {
    presetsEl.innerHTML = state.presets.map((p) => {
      const isAct = normUrl(p.url) === normUrl($("set-url").value);
      return `<button class="filter-pill ${isAct ? "is-active" : ""}" data-url="${escapeHtml(p.url)}" title="${escapeHtml(p.url)}" type="button">${escapeHtml(p.label)}</button>`;
    }).join("");
    presetsEl.querySelectorAll("button").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("set-url").value = btn.dataset.url;
        presetsEl.querySelectorAll("button").forEach((b) => b.classList.toggle("is-active", b === btn));
        testSettingsConnection();
      });
    });
  }

  const activePid = String((state.settings && state.settings.active_provider) || "local").toLowerCase();
  if (clean === activePid) {
    renderModalConnStatus(state.connection);
  } else if (d.requires_key && !d.api_key) {
    renderModalConnStatus({ connected: false, kind: "idle", message: "Нужен API-ключ" });
  } else {
    renderModalConnStatus({ connected: false, kind: "idle", message: "Не проверено" });
  }
}

// Модалка настроек (фиксированный двухколоночный макет, 5 разделов)

export function populateSettingsModal() {
  const s = state.settings;
  state.draftProviders = {};
  const activePid = String(s.active_provider || "local").toLowerCase();
  state.editingProvider = activePid;
  state.openrouterProvider = String(s.openrouter_provider || "").trim().toLowerCase();
  state.openrouterProviderName = String(s.openrouter_provider_name || "");
  state.openrouterAllowFallbacks = Boolean(s.openrouter_allow_fallbacks);
  $("btn-toggle-key").textContent = state.keyVisible ? "Скрыть" : "Показать";
  $("set-timeout").value = String(s.timeout || 120);
  if ($("set-batch")) $("set-batch").value = String(sanitizeBatchSize(s.batch_size));
  if ($("set-char-budget")) $("set-char-budget").value = String(sanitizeBatchCharBudget(s.batch_char_budget));
  if ($("set-concurrency")) $("set-concurrency").value = String(sanitizeAiConcurrency(s.ai_concurrency));
  $("set-autoconnect").checked = Boolean(s.auto_connect !== false);
  $("set-fast-nothink").checked = Boolean(s.fast_no_think !== false);
  $("set-verify-review").checked = Boolean(s.verify_review_edits !== false);
  if ($("set-ai-arbiter")) $("set-ai-arbiter").checked = s.ai_arbiter_enabled !== false;
  if ($("set-check-updates")) $("set-check-updates").checked = s.check_updates_on_start !== false;
  if ($("set-meta-write")) $("set-meta-write").checked = Boolean(s.metadata_write_to_file);
  if ($("set-meta-review")) $("set-meta-review").checked = s.metadata_review_on_save !== "off";
  if ($("set-auto-normalize-authors")) $("set-auto-normalize-authors").checked = Boolean(s.auto_normalize_authors);
  renderSettingsUpdateBlock();
  if ($("set-library-dir")) $("set-library-dir").value = s.library_dir || "";
  if ($("set-backup-source")) $("set-backup-source").checked = Boolean(s.backup_source !== false);
  setSaveMode(state.saveMode || s.save_mode || "library", false);

  selectSettingsProvider(activePid, false);

  const terms = Array.isArray(s.custom_dictionary) ? s.custom_dictionary : [];
  state.settingsCustomDictTerms = terms.map((x) => String(x || "").trim()).filter(Boolean);
  state.settingsDictAutoQuery = "";
  if ($("set-dict-auto-search")) $("set-dict-auto-search").value = "";
  renderCustomDictTags();
  renderAutoDictPills();
}

export async function refreshSettingsDictionary() {
  if (!api() || !api().get_book_dictionary) return;
  try {
    const res = await api().get_book_dictionary(state.activeId || "");
    if (!res || !res.ok) return;
    state.settingsDictAutoNames = Array.isArray(res.auto_names) ? res.auto_names : [];
    state.settingsDictExcludedTerms = Array.isArray(res.excluded_auto_terms) ? res.excluded_auto_terms : [];
    renderAutoDictPills();
    if (Array.isArray(res.custom_terms)) {
      state.settingsCustomDictTerms = res.custom_terms.map((x) => String(x || "").trim()).filter(Boolean);
      renderCustomDictTags();
    }
  } catch (_e) {
    // Игнорируем ошибку загрузки словаря в автономном окружении
  }
}

export function renderModalConnStatus(c) {
  const box = $("settings-conn-status");
  const txt = $("settings-conn-text");
  const reason = $("settings-conn-reason");
  if (!box || !txt) return;
  box.className = "conn-inline-status";
  if (reason) {
    reason.textContent = "";
    reason.classList.add("hidden");
  }
  if (!c) return;
  const latStr = c.latency_ms != null ? ` (${c.latency_ms} мс)` : "";
  box.title = (c.message || "") + latStr;
  const showReason = () => {
    if (reason && c.message) {
      reason.textContent = c.message;
      reason.classList.remove("hidden");
    }
  };
  if (c.connected) {
    box.classList.add("is-ok");
    txt.textContent = "Подключено";
  } else if (c.kind === "auth") {
    box.classList.add("is-err");
    txt.textContent = "Неверный API-ключ";
    showReason();
  } else if (c.kind === "empty" || c.kind === "connection" || c.kind === "offline") {
    box.classList.add("is-warn");
    txt.textContent = "Не подключено";
    showReason();
  } else if (c.kind === "idle") {
    txt.textContent = c.message || "Не проверено";
  } else {
    box.classList.add("is-err");
    txt.textContent = "Не подключено";
    showReason();
  }
}

export function openSettingsModal(tabId = "providers") {
  toggleModelSwitcher(false);
  toggleSettingsModelDropdown(false);
  populateSettingsModal();
  setSettingsTab(typeof tabId === "string" ? tabId : "providers");
  $("modal-settings").classList.remove("hidden");
  syncSettingsNavIndicator(true);
  refreshSettingsDictionary();
}

export function closeSettingsModal() {
  toggleSettingsModelDropdown(false);
  $("modal-settings").classList.add("hidden");
}

export function setGuideTab(tabId) {
  const clean = (tabId === "models" || tabId === "settings" || tabId === "resume") ? tabId : "modes";
  document.querySelectorAll("#guide-tabs [data-guide-tab]").forEach((btn) => {
    const active = btn.dataset.guideTab === clean;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", String(active));
    if (active && typeof btn.scrollIntoView === "function") {
      btn.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
  });
  ["modes", "models", "settings", "resume"].forEach((id) => {
    const panel = $(`guide-panel-${id}`);
    if (panel) panel.classList.toggle("hidden", id !== clean);
  });
}

export function openGuideModal(tab = "modes") {
  toggleModelSwitcher(false);
  setGuideTab(tab);
  $("modal-guide").classList.remove("hidden");
}

export function closeGuideModal() {
  $("modal-guide").classList.add("hidden");
}

export function buildBookStatsFromLibraryEntry(e) {
  if (!e) return null;
  const usedAi = Boolean(e.used_ai);
  const pid = String(e.provider_id || (usedAi ? (e.ai_usage && e.ai_usage.provider_id) || "" : "")).toLowerCase();
  let provLabel = e.provider_label || "";
  if (!provLabel) {
    if (!usedAi) provLabel = "Без ИИ (только типографика)";
    else if (pid) provLabel = getProviderDef(pid).title || pid;
    else provLabel = "ИИ";
  }
  const acc = Number(e.accepted_count || 0);
  const pen = Number(e.pending_review_count || 0);
  const rej = Number(e.rejected_count || 0);
  const totEd = Number(e.edits_total || (acc + pen + rej));
  const authorDisplay = normalizeAuthorDisplay(e.author_display || e.book_author_display || e.author || "");
  return {
    book_title: e.title || "Книга",
    book_author: e.author || "",
    book_author_display: authorDisplay,
    author_display: authorDisplay,
    status: e.status || "done",
    elapsed_sec: Number(e.elapsed_sec || 0),
    finished_at: Number(e.finished_at || e.updated_at || 0),
    used_ai: usedAi,
    provider_id: pid,
    provider_label: provLabel,
    model: e.model || (e.ai_usage && e.ai_usage.model) || "",
    proofread_mode: e.proofread_mode || "",
    fast_no_think: e.fast_no_think !== false,
    save_mode: e.save_mode || "",
    ai_usage: e.ai_usage || null,
    totals: e.totals || {},
    edits_total: totEd,
    accepted_count: acc,
    pending_count: pen,
    rejected_count: rej,
  };
}

export function getActiveBookStats() {
  const activeQ = state.queue.find((x) => x.id === state.activeId) || null;
  const pv = (state.activePreview && (!activeQ || state.activePreview.id === activeQ.id))
    ? state.activePreview
    : null;
  let base = (pv && pv.run_stats) || (activeQ && activeQ.run_stats) || null;
  if (!base && state.lastRunResult && (!activeQ || !state.lastRunResult.itemId || state.lastRunResult.itemId === activeQ.id)) {
    const r = state.lastRunResult;
    const pid = String(r.providerId || "").toLowerCase();
    base = {
      book_title: (activeQ && (activeQ.book_title || activeQ.name)) || r.bookName || "Книга",
      book_author: (activeQ && activeQ.book_author) || r.bookAuthor || "",
      book_author_display: normalizeAuthorDisplay(
        (activeQ && (activeQ.book_author_display || activeQ.author_display || activeQ.book_author))
          || r.bookAuthorDisplay || r.bookAuthor || ""
      ),
      status: (activeQ && activeQ.status) || "done",
      elapsed_sec: Number(r.elapsedSec || 0),
      finished_at: 0,
      used_ai: Boolean(r.usedAi),
      provider_id: pid,
      provider_label: r.usedAi ? (pid ? (getProviderDef(pid).title || pid) : "ИИ") : "Без ИИ (только типографика)",
      model: r.model || (r.aiUsage && r.aiUsage.model) || "",
      proofread_mode: "",
      fast_no_think: true,
      save_mode: (state.settings && state.settings.save_mode) || "",
      ai_usage: r.aiUsage || null,
      totals: r.totals || {},
      edits_total: Number(r.editsTotal || 0),
      accepted_count: 0,
      pending_count: 0,
      rejected_count: 0,
    };
  }
  if (!base) return null;
  const out = { ...base };
  if (pv && Array.isArray(pv.edits)) {
    const cards = pv.edits;
    out.edits_total = cards.length;
    out.accepted_count = cards.filter((c) => (c.decision || "accepted") === "accepted").length;
    out.pending_count = cards.filter((c) => c.decision === "pending").length;
    out.rejected_count = cards.filter((c) => c.decision === "rejected").length;
  }
  return out;
}

export function updateStatsButtonVisibility() {
  const hasStats = Boolean(!state.running && getActiveBookStats());
  if ($("btn-book-stats")) $("btn-book-stats").classList.toggle("hidden", !hasStats);
}

export function renderBookStatsModal(s) {
  if (!s) return;
  const u = s.ai_usage && typeof s.ai_usage === "object" ? s.ai_usage : null;
  const authorDisplay = normalizeAuthorDisplay(
    s.book_author_display || s.author_display || s.book_author || s.author
  );
  const subParts = [s.book_title || "Книга", authorDisplay];
  if (s.finished_at) subParts.push(formatLibDate(s.finished_at));
  $("bstat-subtitle").textContent = subParts.filter(Boolean).join(" · ");

  const durStr = formatDurationHuman(s.elapsed_sec);
  const hasTokens = Boolean(u && Number(u.total_tokens || 0) > 0);
  const costVal = !s.used_ai
    ? "—"
    : (u && u.is_local)
      ? "$0.00"
      : (u && u.cost_usd != null ? formatCostUsdShort(u.cost_usd, false) : "—");
  const costSub = !s.used_ai
    ? "без ИИ"
    : (u && u.is_local)
      ? "локально"
      : (u && u.estimated
        ? "оценка"
        : (u && u.cost_source === "api_billing"
          ? "за запуск · по факту API"
          : (u && u.price_source === "api" ? "за запуск · по тарифу" : "за запуск")));
  const tokVal = hasTokens ? formatTokensCompact(u.total_tokens) : "—";
  const tokSub = hasTokens && Number(u.requests || 0) > 0 ? `${u.requests} запр.` : (s.used_ai ? "0 запр." : "без ИИ");
  const edTotal = Number(s.edits_total || 0);
  const edSub = edTotal > 0
    ? `${TERMS.decisionsSummary(Number(s.accepted_count) || 0, Number(s.rejected_count) || 0)}${s.pending_count ? ` · на проверке: ${formatSpacedInt(s.pending_count)}` : ""}`
    : "без правок";

  $("bstat-kpi-grid").innerHTML = [
    ["Время", durStr, s.status === "stopped" ? "на паузе" : "итого"],
    ["Стоимость", costVal, costSub || "расход ИИ"],
    ["Токены", tokVal, tokSub],
    ["Правки", String(edTotal), edSub],
  ].map(([lbl, val, sub]) => `
    <div class="bstat-kpi">
      <span class="bstat-kpi-lbl">${escapeHtml(lbl)}</span>
      <span class="bstat-kpi-val tabular" title="${escapeHtml(val)}">${escapeHtml(val)}</span>
      <span class="bstat-kpi-sub" title="${escapeHtml(sub)}">${escapeHtml(sub)}</span>
    </div>
  `).join("");

  const runRows = [
    ["Провайдер", s.provider_label || "—"],
    ["Модель", s.used_ai ? (s.model || "—") : "Не использовалась"],
    ["Режим", formatProofreadModeRu(s.proofread_mode, s.used_ai)],
  ];
  if (s.used_ai) {
    runRows.push(["Рассуждения", s.fast_no_think ? "Отключены (быстрый режим)" : "Включены"]);
  }
  if (s.save_mode) {
    runRows.push(["Сохранение", formatSaveModeRu(s.save_mode, sidecarSuffix(s.out_format || defaultFormat()))]);
    if (s.out_format || (state.outputFormats || []).length > 1) {
      runRows.push(["Формат книги", formatLabel(s.out_format || defaultFormat())]);
    }
  }
  $("bstat-run-kv").innerHTML = runRows.map(([k, v]) => `
    <div class="bstat-kv-row">
      <span class="bstat-kv-k">${escapeHtml(k)}</span>
      <span class="bstat-kv-v">${escapeHtml(v)}</span>
    </div>
  `).join("");

  const tokSection = $("bstat-tokens-section");
  if (hasTokens) {
    tokSection.classList.remove("hidden");
    const tRows = [
      ["Вход (prompt)", formatSpacedInt(u.prompt_tokens || 0)],
      ["Кэш (cached)", formatSpacedInt(u.cached_tokens || 0)],
      ["Выход (completion)", formatSpacedInt(u.completion_tokens || 0)],
    ];
    if (Number(u.reasoning_tokens || 0) > 0) {
      tRows.push(["Рассуждения (reasoning)", formatSpacedInt(u.reasoning_tokens)]);
    }
    tRows.push(["Тариф", u.is_local ? "$0.00 (локальный сервер)" : formatPriceRateRu(u)]);
    $("bstat-tokens-kv").innerHTML = tRows.map(([k, v]) => `
      <div class="bstat-kv-row">
        <span class="bstat-kv-k">${escapeHtml(k)}</span>
        <span class="bstat-kv-v tabular">${escapeHtml(v)}</span>
      </div>
    `).join("");
  } else {
    tokSection.classList.add("hidden");
  }

  const t = s.totals || {};
  const catList = [
    ["Типографика", Number(t.typography_fixed || 0)],
    ["Корректура текста", Number(t.text_corrected || 0)],
    ["Всего в абзацах", Number(t.paragraphs_fixed || 0)],
    ["Главы", Number(t.headings_found || 0)],
    ["OCR-склейки", Number(t.ocr_merged || 0)],
    ["Битые ссылки", Number(t.broken_links_removed || 0)],
    ["Метаданные", Number(t.metadata_restored || 0)],
  ].filter(([, val]) => val > 0);
  const edSection = $("bstat-edits-section");
  if (catList.length) {
    edSection.classList.remove("hidden");
    $("bstat-edits-pills").innerHTML = catList.map(([lbl, val]) => `
      <span class="bstat-pill"><span>${escapeHtml(lbl)}</span><strong class="tabular">${val}</strong></span>
    `).join("");
  } else {
    edSection.classList.add("hidden");
  }

  const lines = [
    `Книга: ${s.book_title || "Книга"} (${authorDisplay})`,
    `Время: ${durStr}`,
    `Провайдер: ${s.provider_label || "—"}`,
    `Модель: ${s.used_ai ? (s.model || "—") : "без ИИ"}`,
    `Режим: ${formatProofreadModeRu(s.proofread_mode, s.used_ai)}`,
    `Правки: всего ${edTotal} (принято ${s.accepted_count}, на проверке ${s.pending_count}, отклонено ${s.rejected_count})`,
  ];
  if (hasTokens) {
    lines.push(`Токены: ${u.total_tokens} (вход ${u.prompt_tokens || 0}, кэш ${u.cached_tokens || 0}, выход ${u.completion_tokens || 0}, рассуждения ${u.reasoning_tokens || 0}), запросов: ${u.requests || 0}`);
    lines.push(`Стоимость: ${costVal}${costSub ? ` (${costSub})` : ""}`);
  }
  state._openedBookStatsText = lines.join("\n");
}

export function openBookStatsModal(customStats = null) {
  toggleModelSwitcher(false);
  const target = customStats || getActiveBookStats();
  if (!target) {
    showToast("Статистика появится после обработки книги", "info");
    return;
  }
  state._statsFromLibrary = Boolean(customStats);
  renderBookStatsModal(target);
  $("modal-book-stats").classList.remove("hidden");
}

export function closeBookStatsModal() {
  $("modal-book-stats").classList.add("hidden");
  state._statsFromLibrary = false;
}

export async function copyBookStatsReport() {
  const txt = state._openedBookStatsText || "";
  if (!txt) return;
  try {
    await navigator.clipboard.writeText(txt);
    showToast("Отчёт о статистике скопирован", "ok");
  } catch (_) {
    const ta = document.createElement("textarea");
    ta.value = txt;
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
      showToast("Отчёт о статистике скопирован", "ok");
    } catch (__) {
      showToast("Не удалось скопировать в буфер", "warn");
    } finally {
      ta.remove();
    }
  }
}

export async function testSettingsConnection() {
  if (!api()) return;
  flushCurrentProviderDraft();
  const pid = String(state.editingProvider || "local").toLowerCase();
  const btn = $("btn-test-conn");
  const refBtn = $("btn-refresh-models");
  if (btn) btn.disabled = true;
  if (refBtn) {
    refBtn.disabled = true;
    refBtn.classList.add("is-spin");
  }
  if ($("settings-conn-status")) $("settings-conn-status").className = "conn-inline-status";
  if ($("settings-conn-text")) $("settings-conn-text").textContent = "Проверка и загрузка моделей…";

  const res = await api().test_connection(
    $("set-url").value.trim(),
    $("set-key").value.trim(),
    Number($("set-timeout").value || 120),
    pid
  );
  if (btn) btn.disabled = false;
  if (refBtn) {
    refBtn.disabled = false;
    refBtn.classList.remove("is-spin");
  }

  state.connection = res;
  if (res.ok) {
    state.models = res.models || [];
    if (Array.isArray(res.models_meta)) state.modelsMeta = res.models_meta;
    if (res.active_pricing) state.activePricing = res.active_pricing;
    if (res.settings) state.settings = res.settings;
    state.draftProviders[pid] = {
      ...getProviderSlot(pid),
      model: res.selected_model || (state.draftProviders[pid] && state.draftProviders[pid].model) || "",
    };
    selectSettingsProvider(pid, false);
    renderModalConnStatus(res);
    renderModelSwitcher();
    showToast(`Подключено (${getProviderDef(pid).label}): ${formatShortModelName(res.selected_model)}`, "ok");
  } else {
    renderModalConnStatus(res);
    // A3/F5: ручная проверка, которая не удалась, сообщает об этом тостом с причиной.
    // «warn», а не «error»: причина уже видна в модалке, а тост ошибки не закрывается сам
    // и оставался висеть поверх всех следующих экранов.
    showToast(res.message || "Не удалось подключиться к ИИ. Проверьте адрес сервера.", "warn");
  }
  renderHeaderAiStatus();
}

export async function saveSettingsFromModal() {
  if (!api()) return;
  flushCurrentProviderDraft();
  const pid = String(state.editingProvider || state.settings.active_provider || "local").toLowerCase();
  const activeDraft = getEditingProviderDraft(pid);

  const providersPatch = {};
  for (const pdef of getProviderDefs()) {
    const d = getEditingProviderDraft(pdef.id);
    providersPatch[pdef.id] = {
      base_url: d.base_url,
      api_key: d.api_key,
      model: d.model,
      models_cache: Array.isArray(d.models_cache) ? d.models_cache : [],
    };
  }

  if ($("set-dict-add-input") && $("set-dict-add-input").value.trim()) {
    addCustomDictTerms($("set-dict-add-input").value);
  }
  const rawDict = ($("set-custom-dict") ? $("set-custom-dict").value : "") || "";
  const terms = rawDict.split(/[,;\n\r]+/).map((s) => s.trim()).filter(Boolean);
  const orTag = String(state.openrouterProvider || "").trim().toLowerCase();
  const orEp = (Array.isArray(state.openrouterEndpoints) ? state.openrouterEndpoints : [])
    .find((x) => String(x.tag || "").toLowerCase() === orTag);
  const orName = orTag ? String((orEp && orEp.provider_name) || state.openrouterProviderName || "") : "";
  const orFallbacks = $("set-or-allow-fallbacks")
    ? Boolean($("set-or-allow-fallbacks").checked)
    : Boolean(state.openrouterAllowFallbacks);
  const patch = {
    active_provider: pid,
    providers: providersPatch,
    openrouter_provider: orTag,
    openrouter_provider_name: orName,
    openrouter_allow_fallbacks: orFallbacks,
    base_url: activeDraft.base_url,
    api_key: activeDraft.api_key,
    model: activeDraft.model,
    timeout: Number($("set-timeout").value || 120),
    batch_size: sanitizeBatchSize($("set-batch") ? $("set-batch").value : state.settings.batch_size),
    batch_char_budget: sanitizeBatchCharBudget($("set-char-budget") ? $("set-char-budget").value : state.settings.batch_char_budget),
    ai_concurrency: sanitizeAiConcurrency($("set-concurrency") ? $("set-concurrency").value : state.settings.ai_concurrency),
    max_parallel_books: sanitizeParallelBooks(state.settings.max_parallel_books),
    auto_connect: $("set-autoconnect").checked,
    fast_no_think: $("set-fast-nothink").checked,
    verify_review_edits: $("set-verify-review").checked,
    ai_arbiter_enabled: $("set-ai-arbiter") ? $("set-ai-arbiter").checked : true,
    check_updates_on_start: $("set-check-updates") ? $("set-check-updates").checked : true,
    metadata_write_to_file: $("set-meta-write") ? $("set-meta-write").checked : Boolean(state.settings.metadata_write_to_file),
    auto_normalize_authors: $("set-auto-normalize-authors") ? $("set-auto-normalize-authors").checked : Boolean(state.settings.auto_normalize_authors),
    metadata_review_on_save: $("set-meta-review")
      ? ($("set-meta-review").checked ? "ask" : "off")
      : (state.settings.metadata_review_on_save === "off" ? "off" : "ask"),
    backup_source: $("set-backup-source") ? $("set-backup-source").checked : true,
    save_mode: state.saveMode,
    use_ai: Boolean(state.settings.use_ai),
  };
  const res = await api().save_settings(patch);
  if (api().save_custom_dictionary) {
    const dres = await api().save_custom_dictionary(terms);
    if (dres && dres.ok && res && res.settings) {
      res.settings.custom_dictionary = dres.custom_terms || terms;
    }
  }
  if (res && res.ok) {
    state.settings = res.settings;
    state.connection = res.connection || state.connection;
    if (Array.isArray(res.models)) state.models = res.models;
    if (Array.isArray(res.models_meta)) state.modelsMeta = res.models_meta;
    if (res.active_pricing) state.activePricing = res.active_pricing;
    state.openrouterProvider = String(res.settings.openrouter_provider || "").trim().toLowerCase();
    state.openrouterProviderName = String(res.settings.openrouter_provider_name || "");
    state.openrouterAllowFallbacks = Boolean(res.settings.openrouter_allow_fallbacks);
    syncTaskControlsUI();
    updateLibraryDirLabels();
    renderHeaderAiStatus();
    renderModelSwitcher();
    closeSettingsModal();
    showToast("Настройки сохранены", "ok");
  }
}

// Запуск с pre-flight проверкой

export function currentRunOptions() {
  const checkpointAction = state.checkpointAction || "resume";
  const checkedIds = (state.queue || [])
    .filter((x) => x && state.checkedQueueIds && state.checkedQueueIds.has(x.id) && x.status !== "running")
    .map((x) => x.id);
  return {
    item_id: checkedIds.length === 1 ? checkedIds[0] : "",
    item_ids: checkedIds,
    checkpoint_action: checkpointAction,
    use_ai: Boolean(state.settings.use_ai),
    fix_encoding: $("chk-encoding").checked,
    fix_structure: $("chk-structure").checked,
    fix_typography: $("chk-typography").checked,
    ai_metadata: $("chk-ai-meta").checked,
    ai_headings: $("chk-ai-headings").checked,
    ai_ocr: $("chk-ai-ocr").checked,
    ai_proofread: $("chk-ai-proofread").checked,
    proofread_mode: state.settings.proofread_mode || "smart",
    fast_no_think: state.settings.fast_no_think !== false,
    verify_review_edits: state.settings.verify_review_edits !== false,
    ai_arbiter_enabled: state.settings.ai_arbiter_enabled !== false,
    batch_size: sanitizeBatchSize(state.settings.batch_size),
    batch_char_budget: sanitizeBatchCharBudget(state.settings.batch_char_budget),
    ai_concurrency: sanitizeAiConcurrency(state.settings.ai_concurrency),
    max_parallel_books: sanitizeParallelBooks(state.settings.max_parallel_books),
    save_mode: state.saveMode,
  };
}

export async function handleRunClick() {
  if (!api()) return;
  if (state.running) {
    const toEnqueue = (state.queue || [])
      .filter((x) => x && state.checkedQueueIds && state.checkedQueueIds.has(x.id) && x.status !== "running" && !x.in_current_run)
      .map((x) => x.id);
    if (!toEnqueue.length || !api().enqueue_items) return;
    const res = await api().enqueue_items(toEnqueue);
    if (res && res.ok) {
      const enqSet = new Set(Array.isArray(res.enqueued) ? res.enqueued : toEnqueue);
      for (const q of state.queue || []) {
        if (q && enqSet.has(q.id)) q.in_current_run = true;
      }
      showToast(`Добавлено в очередь: ${enqSet.size}`, "ok");
      const btn = $("btn-run");
      if (btn) {
        btn.disabled = true;
        btn.setAttribute("aria-disabled", "true");
      }
    } else if (res && res.message) {
      showToast(res.message, "warn");
    }
    return;
  }
  const opts = currentRunOptions();
  if (state.queue.length > 0 && (!opts.item_ids || !opts.item_ids.length)) {
    showToast("Отметьте хотя бы одну книгу для обработки", "warn");
    return;
  }
  const pf = await api().preflight_check(opts);
  if (!pf.ok && pf.reason === "empty") {
    showToast(pf.message, "warn");
    return;
  }
  if (!pf || typeof pf.ready === "undefined") {
    // Нет нормального ответа preflight — это сбой связи с приложением, а не «ИИ не подключён».
    showToast((pf && pf.message) || "Нет связи с приложением. Подождите несколько секунд и повторите.", "error");
    return;
  }
  if (!pf.ready) {
    $("preflight-title").textContent = pf.title || "ИИ не подключён";
    $("preflight-msg").textContent = pf.message || "";
    $("modal-preflight").classList.remove("hidden");
    return;
  }
  state.libraryOpen = false;
  await api().start_processing(opts, false);
  state.checkpointAction = "resume";
}
