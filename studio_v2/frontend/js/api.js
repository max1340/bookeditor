/* Транспорт frontend ↔ backend: локальный HTTP/SSE сервер (app.server).
 *
 * В desktop-режиме окно pywebview открывается с http://127.0.0.1:PORT,
 * поэтому весь обмен идёт через REST/SSE. Нативный pywebview-мост
 * остаётся только как fallback для прямого открытия файла (file://)
 * и для нативных ОС-операций, недоступных браузеру.
 */

import { t } from "./i18n.js";

export function nativeApi() {
  return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
}

function httpMode() {
  return window.location.protocol === "http:" || window.location.protocol === "https:";
}

const REQUEST_TIMEOUT_MS = 30000;
const UPLOAD_TIMEOUT_MS = 5 * 60 * 1000;
const POLL_REQUEST_TIMEOUT_MS = 5000;
const POLL_INTERVAL_MS = 300;
const POLL_MAX_RUNTIME_MS = 5 * 60 * 1000;
const SSE_RECONNECT_DELAY_MS = 5000;

// Состояние связи с локальным сервером: «потеряна» после двух подряд сбоев запроса.
let connFailStreak = 0;
let connLost = false;
let connListener = null;

export function isConnectionLost() {
  return connLost;
}

export function setConnectionListener(fn) {
  connListener = typeof fn === "function" ? fn : null;
}

function noteConnection(ok) {
  if (ok) {
    connFailStreak = 0;
    if (connLost) {
      connLost = false;
      if (connListener) connListener(false);
    }
    return;
  }
  connFailStreak += 1;
  if (connFailStreak >= 2 && !connLost) {
    connLost = true;
    if (connListener) connListener(true);
  }
}

// Пользователю — без голого HTTP-кода; сам код остаётся в поле status.
function httpErrorMessage(status) {
  if (status === 400) return t("api.err400");
  if (status === 413) return t("api.err413");
  if (status === 404) return t("api.err404");
  if (status >= 500) return t("api.err500");
  return t("api.err500");
}

async function requestJson(url, body, timeoutMs) {
  const timeout = Number.isFinite(timeoutMs) && timeoutMs > 0 ? timeoutMs : REQUEST_TIMEOUT_MS;
  const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
  let timer = null;
  let timedOut = false;
  if (controller) {
    timer = setTimeout(() => {
      timedOut = true;
      try { controller.abort(); } catch (_e) { /* уже прервано */ }
    }, timeout);
  }
  try {
    const res = await fetch(url, {
      method: body === undefined ? "GET" : "POST",
      headers: body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body || {}),
      signal: controller ? controller.signal : undefined,
    });
    noteConnection(true);
    let data = await res.json().catch(() => null);
    if (!data || typeof data !== "object" || Array.isArray(data)) {
      data = {};
    }
    if (!res.ok) {
      if (data.ok === undefined) data.ok = false;
      if (!data.message) data.message = httpErrorMessage(res.status);
      if (data.status === undefined) data.status = res.status;
    }
    return data;
  } catch (_e) {
    if (timedOut) {
      return { ok: false, message: t("api.timeout"), timeout: true };
    }
    noteConnection(false);
    return { ok: false, message: t("api.offline") };
  } finally {
    if (timer) clearTimeout(timer);
  }
}

function post(path, body) {
  return requestJson(path, body === undefined ? {} : body);
}

// Очередь событий: наполняется либо SSE, либо REST-fallback (/api/events/poll).
// Источники эксклюзивны: одновременно активен только один из них.
let eventsSource = null;
let eventQueue = [];
let pollTimer = null;
let pollStartedAt = 0;
let pollInFlight = false;
let sseRetryTimer = null;

function enqueueEvents(events) {
  if (!Array.isArray(events) || !events.length) return;
  for (const ev of events) {
    if (ev && typeof ev === "object") eventQueue.push(ev);
  }
  if (eventQueue.length > 5000) eventQueue.splice(0, eventQueue.length - 5000);
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
  pollStartedAt = 0;
  pollInFlight = false;
}

async function pollEventsOnce() {
  if (eventsSource || pollInFlight) return;
  pollInFlight = true;
  try {
    const res = await requestJson("/api/events/poll", undefined, POLL_REQUEST_TIMEOUT_MS);
    // Ответ уже забрал события с сервера — доставляем их всегда, даже если
    // параллельно успел открыться SSE (повторной выдачи сервер не делает).
    if (res && res.ok && Array.isArray(res.events)) enqueueEvents(res.events);
  } finally {
    pollInFlight = false;
  }
}

function scheduleSseReconnect() {
  if (sseRetryTimer) return;
  sseRetryTimer = setTimeout(() => {
    sseRetryTimer = null;
    if (eventsSource || !pollTimer) return;
    // Эксклюзивное переключение: сначала полностью останавливаем REST-polling.
    stopPolling();
    openEventSource();
  }, SSE_RECONNECT_DELAY_MS);
}

function startPolling() {
  if (pollTimer || eventsSource) return;
  pollStartedAt = Date.now();
  pollTimer = setInterval(() => {
    if (eventsSource) {
      stopPolling();
      return;
    }
    if (Date.now() - pollStartedAt > POLL_MAX_RUNTIME_MS) {
      // Ограниченное окно fallback: пробуем вернуться к SSE.
      stopPolling();
      openEventSource();
      scheduleSseReconnect();
      return;
    }
    pollEventsOnce();
  }, POLL_INTERVAL_MS);
  pollEventsOnce();
  scheduleSseReconnect();
}

function openEventSource() {
  if (eventsSource || typeof EventSource === "undefined") {
    if (typeof EventSource === "undefined") startPolling();
    return;
  }
  // Эксклюзивность: SSE открывается только при остановленном REST-polling.
  stopPolling();
  try {
    const source = new EventSource("/api/events");
    eventsSource = source;
    source.onopen = () => {
      if (eventsSource !== source) return;
      stopPolling();
    };
    source.onmessage = (e) => {
      if (eventsSource !== source) return;
      try {
        enqueueEvents([JSON.parse(e.data)]);
      } catch (_err) {
        return;
      }
    };
    source.onerror = () => {
      if (eventsSource !== source) return;
      try { source.close(); } catch (_e) { /* уже закрыт */ }
      eventsSource = null;
      startPolling();
    };
  } catch (_e) {
    eventsSource = null;
    startPolling();
  }
}

function ensureEvents() {
  if (eventsSource || pollTimer || typeof EventSource === "undefined") {
    if (!eventsSource && !pollTimer && typeof EventSource === "undefined") startPolling();
    return;
  }
  openEventSource();
}

// Браузерный fallback выбора файлов: системный диалог недоступен без pywebview.
function uploadViaInput(folder) {
  return new Promise((resolve) => {
    const input = document.createElement("input");
    input.type = "file";
    input.multiple = !folder;
    input.style.display = "none";
    if (folder) {
      input.webkitdirectory = true;
      input.setAttribute("webkitdirectory", "");
    } else {
      input.accept = ".fb2,.zip,.txt,.md,.rtf,.html,.htm,.xhtml,.docx,.epub,.opf";
    }
    document.body.appendChild(input);
    let settled = false;
    let focusTimer = null;
    let focusHandler = null;
    let cancelTimer = null;
    const cleanup = () => {
      if (focusTimer) { clearTimeout(focusTimer); focusTimer = null; }
      if (cancelTimer) { clearTimeout(cancelTimer); cancelTimer = null; }
      if (focusHandler) {
        window.removeEventListener("focus", focusHandler);
        focusHandler = null;
      }
      input.remove();
    };
    const finish = (value) => {
      if (settled) return;
      settled = true;
      cleanup();
      resolve(value);
    };
    const cancelledResult = () => ({ ok: true, cancelled: true, added: 0, source: "upload" });
    input.addEventListener("cancel", () => finish(cancelledResult()));
    input.addEventListener("change", async () => {
      const files = Array.from(input.files || []);
      if (!files.length) {
        finish(cancelledResult());
        return;
      }
      const form = new FormData();
      for (const file of files) form.append("files", file);
      if (typeof window !== "undefined" && typeof window.dispatchEvent === "function" && typeof CustomEvent === "function") {
        window.dispatchEvent(new CustomEvent("fb2-upload-start", { detail: { total: files.length, source: "upload" } }));
      }
      const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
      let timedOut = false;
      if (controller) {
        cancelTimer = setTimeout(() => {
          timedOut = true;
          try { controller.abort(); } catch (_e) { /* уже прервано */ }
        }, UPLOAD_TIMEOUT_MS);
      }
      try {
        const res = await fetch("/api/books/upload", {
          method: "POST",
          body: form,
          signal: controller ? controller.signal : undefined,
        });
        let data = await res.json().catch(() => null);
        if (!data || typeof data !== "object" || Array.isArray(data)) {
          data = {};
        }
        if (!res.ok) {
          if (data.ok === undefined) data.ok = false;
          if (!data.message) data.message = httpErrorMessage(res.status);
          if (data.status === undefined) data.status = res.status;
        }
        if (Array.isArray(data.upload_issues) && !Array.isArray(data.issues)) {
          data.issues = data.upload_issues;
        }
        if (data.source === undefined) data.source = "upload";
        finish(data);
      } catch (_e) {
        if (timedOut) {
          finish({ ok: false, message: t("api.uploadTimeout"), timeout: true, source: "upload" });
        } else {
          finish({ ok: false, message: t("api.uploadOffline"), source: "upload" });
        }
      } finally {
        if (cancelTimer) { clearTimeout(cancelTimer); cancelTimer = null; }
        if (typeof window !== "undefined" && typeof window.dispatchEvent === "function" && typeof CustomEvent === "function") {
          window.dispatchEvent(new CustomEvent("fb2-upload-end", { detail: { source: "upload" } }));
        }
      }
    });
    // Fallback для старых браузеров без события cancel: после возврата фокуса
    // в окно, если change так и не пришёл, считаем диалог отменённым.
    focusHandler = () => {
      if (settled) return;
      if (focusTimer) clearTimeout(focusTimer);
      focusTimer = setTimeout(() => {
        if (settled) return;
        const files = input.files ? Array.from(input.files) : [];
        if (!files.length) finish(cancelledResult());
      }, 500);
    };
    window.addEventListener("focus", focusHandler);
    input.click();
  });
}

const EXTERNAL_HOSTS = ["openrouter.ai", "aistudio.google.com", "github.com", "platform.openai.com"];

const fetchOpenRouterEndpointsRequest = (model, refresh) =>
  requestJson("/api/openrouter/endpoints?model=" + encodeURIComponent(String(model || "")) + (refresh ? "&refresh=1" : ""));

const httpFacade = {
  get_initial_state: () => requestJson("/api/state"),
  poll_events: async () => {
    ensureEvents();
    return eventQueue.splice(0, eventQueue.length);
  },
  save_settings: (patch) => post("/api/settings", { patch: patch || {} }),
  reset_model_prefs: (provider_id) => post("/api/settings/model-prefs/reset", { provider_id: provider_id || "" }),
  fetch_openrouter_endpoints: fetchOpenRouterEndpointsRequest,
  fetchOpenRouterEndpoints: fetchOpenRouterEndpointsRequest,
  save_provider_config: (provider_id, patch) => post(`/api/providers/${encodeURIComponent(provider_id)}/config`, { patch: patch || {} }),
  select_quick_model: (provider_id, model_id) => post(`/api/providers/${encodeURIComponent(provider_id)}/select-model`, { model: model_id }),
  fetch_provider_models: (provider_id, base_url, api_key) => post(`/api/providers/${encodeURIComponent(provider_id)}/models`, { base_url: base_url || "", api_key: api_key || "" }),
  test_connection: (base_url, api_key, timeout, provider_id, draft = false) => post("/api/connection/test", { base_url: base_url || "", api_key: api_key || "", timeout: timeout === undefined ? null : timeout, provider_id: provider_id || "", draft }),
  get_book_dictionary: (item_id) => post("/api/dictionary/book", { item_id: item_id || "" }),
  exclude_book_auto_term: (term, item_id) => post("/api/book/auto-terms/exclude", { term: term || "", item_id: item_id || "" }),
  save_custom_dictionary: (terms) => post("/api/dictionary/custom", { terms: terms || [] }),
  get_cost_estimate: (options) => post("/api/processing/cost-estimate", { options: options || {} }),
  preflight_check: (options) => post("/api/processing/preflight", { options: options || {} }),
  cancel_retry_ai: (item_ids) => post("/api/processing/retry-ai/cancel", { options: item_ids && item_ids.length ? { item_ids } : {} }),
  retry_ai: (item_ids) => post("/api/processing/retry-ai", { options: item_ids && item_ids.length ? { item_ids } : {} }),
  retry_ai_later: (item_ids, opts) => post("/api/processing/retry-ai/later", { options: { ...(opts || {}), ...(item_ids && item_ids.length ? { item_ids } : {}) } }),
  switch_model_and_retry: (model, item_ids) => post("/api/processing/switch-model-retry", { options: { model, ...(item_ids && item_ids.length ? { item_ids } : {}) } }),
  cancel_retry_ai_later: () => post("/api/processing/retry-ai/later/cancel", { options: {} }),
  start_processing: (options, force_lxml) => post("/api/processing/start", { options: options || {}, force_lxml: Boolean(force_lxml) }),
  enqueue_items: (item_ids, source_choices) => post("/api/processing/enqueue", { item_ids: Array.isArray(item_ids) ? item_ids : [], source_choices }),
  stop_processing: () => post("/api/processing/stop", {}),
  add_paths: (paths, source) => post("/api/books/add-paths", { paths: paths || [], source: source || "drop" }),
  pick_files: async () => {
    const res = await post("/api/books/pick-files", { source: "picker" });
    if (res && res.ok === false && res.cancelled && !nativeApi()) return uploadViaInput(false);
    return res;
  },
  pick_folder: async () => {
    const res = await post("/api/books/pick-folder", { source: "folder" });
    if (res && res.ok === false && res.cancelled && !nativeApi()) return uploadViaInput(true);
    return res;
  },
  clear_queue: () => post("/api/queue/clear", {}),
  remove_item: (item_id) => post(`/api/items/${encodeURIComponent(item_id)}/remove`, {}),
  select_item: (item_id) => post(`/api/items/${encodeURIComponent(item_id)}/select`, {}),
  set_item_language: (item_id, language) => post(`/api/items/${encodeURIComponent(item_id)}/language`, { language }),
  set_item_output_format: (item_id, format) => post(`/api/items/${encodeURIComponent(item_id)}/output-format`, { format: format || "" }),
  set_queue_output_format: (ids, format) => post("/api/queue/output-format", { ids: Array.isArray(ids) ? ids : [], format: format || "" }),
  convert_library_entry: (entry_id, format) => post(`/api/library/${encodeURIComponent(entry_id)}/convert`, { format: format || "" }),
  link_library_works: (entry_id, peer_id) => requestJson(`/api/library/${encodeURIComponent(entry_id)}/link-work`, { peer_id }),
  pick_export_folder: () => requestJson("/api/library/pick-export-folder", {}, UPLOAD_TIMEOUT_MS),
  export_library_copy: (entry_id, format, path) => requestJson(`/api/library/${encodeURIComponent(entry_id)}/export-copy`, { format, path }, UPLOAD_TIMEOUT_MS),
  add_library_format: (entry_id, format) => requestJson(`/api/library/${encodeURIComponent(entry_id)}/add-format`, { format }, UPLOAD_TIMEOUT_MS),
  refresh_item_preview: (item_id) => post(`/api/items/${encodeURIComponent(item_id)}/preview/refresh`, {}),
  live_edit_xml: (item_id, editor_xml) => post(`/api/items/${encodeURIComponent(item_id)}/live-xml`, { editor_xml: editor_xml || "" }),
  apply_metadata: (item_id, title, first_name, last_name) => post(`/api/items/${encodeURIComponent(item_id)}/metadata`, { title, first_name, last_name }),
  edit_paragraph: (item_id, p_idx, new_text) => post(`/api/items/${encodeURIComponent(item_id)}/edit-paragraph`, { p_idx, new_text }),
  save_item_edits: (item_id, editor_xml, save_mode, metadata_dismiss_token) => post(`/api/items/${encodeURIComponent(item_id)}/save`, { editor_xml: editor_xml === undefined ? null : editor_xml, save_mode: save_mode || "sidecar", metadata_dismiss_token: metadata_dismiss_token || "" }),
  retry_item_save: (item_id) => post(`/api/items/${encodeURIComponent(item_id)}/retry-save`, {}),
  finalize_item: (item_id, pending_action, save_mode) => post(`/api/items/${encodeURIComponent(item_id)}/finalize`, { pending_action: pending_action || "", save_mode: save_mode || "" }),
  resolve_pending_edits: (item_id, action) => post(`/api/items/${encodeURIComponent(item_id)}/edits/resolve-pending`, { action: action || "" }),
  resume_library_review: (entry_ids) => post("/api/library/resume-review", { entry_ids }),
  finalize_all_ready: (save_mode, item_ids) => post("/api/library/finalize-all", { item_ids, save_mode: save_mode || "" }),
  batch_review_plan: (item_ids) => post("/api/queue/batch-review/plan", { item_ids: item_ids || null }),
  batch_review_run: (item_ids, save, confirm_risky_ids, save_mode) => post("/api/queue/batch-review/run", {
    item_ids: item_ids || null, save: Boolean(save), confirm_risky_ids: confirm_risky_ids || [], save_mode: save_mode || "",
  }),
  get_metadata_proposal: (item_id, force) => post(`/api/items/${encodeURIComponent(item_id)}/metadata-proposal`, { force: Boolean(force) }),
  confirm_metadata_and_save: (item_id, token, values, save_mode) => post(`/api/items/${encodeURIComponent(item_id)}/metadata-confirm`, { token: token || "", values: values || {}, save_mode: save_mode || "sidecar" }),
  update_item_passport: (item_id, values) => post(`/api/items/${encodeURIComponent(item_id)}/passport`, { values: values || {} }),
  revert_item_edits: (item_id) => post(`/api/items/${encodeURIComponent(item_id)}/revert`, {}),
  revert_unmappable_edits: (item_id) => post(`/api/items/${encodeURIComponent(item_id)}/revert-unmappable`, {}),
  discard_item_checkpoint: (item_id) => post(`/api/items/${encodeURIComponent(item_id)}/checkpoint/discard`, {}),
  set_edit_decision: (item_id, edit_id, decision) => post(`/api/items/${encodeURIComponent(item_id)}/edits/decision`, { edit_id, decision }),
  set_edits_decision_bulk: (item_id, edit_ids, decision) => post(`/api/items/${encodeURIComponent(item_id)}/edits/bulk`, { edit_ids: edit_ids || [], decision }),
  accept_edits_batch: (item_id, edit_ids, decision) => post(`/api/items/${encodeURIComponent(item_id)}/edits/batch`, { edit_ids: edit_ids || [], decision: decision || "accepted" }),
  accept_category: (item_id, category_key, decision, pending_only) => post(`/api/items/${encodeURIComponent(item_id)}/edits/category`, { category_key, decision: decision || "accepted", pending_only: Boolean(pending_only) }),
  accept_all_pending: (item_id, filter_kind, query) => post(`/api/items/${encodeURIComponent(item_id)}/edits/accept-all`, { filter_kind: filter_kind || "all", query: query || "" }),
  review_stream_edits: (item_id) => post(`/api/items/${encodeURIComponent(item_id)}/edits/review-stream`, {}),
  accept_confident_edits: (item_id) => post(`/api/items/${encodeURIComponent(item_id)}/edits/accept-confident`, {}),
  restore_decisions_batch: (item_id, prev_decisions) => post(`/api/items/${encodeURIComponent(item_id)}/edits/restore`, { prev_decisions: prev_decisions || null }),
  set_group_decision: (item_id, chapter, decision) => post(`/api/items/${encodeURIComponent(item_id)}/edits/group`, { chapter, decision }),
  get_library: () => requestJson("/api/library"),
  library_trash: (action, token) => action === "list" ? requestJson("/api/library/trash")
    : post(`/api/library/trash/${encodeURIComponent(token)}/${action}`, {}),
  pick_library_dir: () => post("/api/library/pick-dir", {}),
  open_library_root: () => post("/api/library/open-root", {}),
  get_usage_stats: (opts) => post("/api/usage/stats", opts || {}),
  start_queue_metadata_audit: (ids) => post("/api/queue/metadata-audit/start", { ids: ids || null }),
  get_queue_metadata_audit: () => requestJson("/api/queue/metadata-audit/status"),
  apply_queue_metadata_audit: (items, finalize, save_mode) => post("/api/queue/metadata-audit/apply", { items: items || [], finalize: Boolean(finalize), save_mode: save_mode || "" }),
  start_metadata_scan: (ids) => post("/api/library/metadata-scan/start", { ids: ids || null }),
  get_metadata_scan: () => post("/api/library/metadata-scan/status", {}),
  start_integrity_check: (ids) => post("/api/library/integrity/start", { ids: ids || null }),
  get_integrity_check: () => requestJson("/api/library/integrity/status"),
  integrity_cleanup: (paths) => post("/api/library/integrity/cleanup", { paths }),
  integrity_reveal: (path) => post("/api/library/integrity/reveal", { path }),
  cancel_integrity_check: () => post("/api/library/integrity/cancel", {}),
  get_recovery_status: () => requestJson("/api/recovery/status"),
  get_recovery_conflicts: () => requestJson("/api/recovery/conflicts"),
  resolve_recovery_conflict: (opId, choice) => post("/api/recovery/resolve", { op_id: opId, choice }),
  apply_metadata_fixes: (ids, overrides) => post("/api/library/metadata-fix/apply", { ids: ids || null, overrides: overrides || null }),
  dismiss_metadata_check: (id) => post(`/api/library/${encodeURIComponent(id)}/metadata-fix/dismiss`, {}),
  revert_metadata_fix: (id) => post(`/api/library/${encodeURIComponent(id)}/metadata-fix/revert`, {}),
  edit_library_book_metadata: (id, values) => post(`/api/library/${encodeURIComponent(id)}/metadata/edit`, { values: values || {} }),
  open_library_book_folder: (entry_id) => post(`/api/library/${encodeURIComponent(entry_id)}/open-folder`, {}),
  open_library_book_file: (entry_id) => post(`/api/library/${encodeURIComponent(entry_id)}/open-file`, {}),
  open_from_library: (entry_id, options) => post(`/api/library/${encodeURIComponent(entry_id)}/open`, { review_only: Boolean(options && options.review_only) }),
  remove_library_entry: (entry_id, delete_files) => post(`/api/library/${encodeURIComponent(entry_id)}/remove`, { delete_files: Boolean(delete_files) }),
  clear_library: (delete_files) => post("/api/library/clear", { delete_files: Boolean(delete_files) }),
  get_author_overview: () => post("/api/library/authors/overview", {}),
  merge_authors: (sources, into) => post("/api/library/authors/merge", { sources: sources || [], into: into || "" }),
  unmerge_author: (name) => post("/api/library/authors/unmerge", { name: name || "" }),
  dismiss_author_suggestion: (a, b) => post("/api/library/authors/dismiss", { a: a || "", b: b || "" }),
  start_author_ai_check: () => post("/api/library/authors/ai-check", {}),
  open_item_folder: (item_id) => post(`/api/items/${encodeURIComponent(item_id)}/open-folder`, {}),
  open_item_file: (item_id) => post(`/api/items/${encodeURIComponent(item_id)}/open-file`, {}),
  open_logs_folder: () => post("/api/logs/open", {}),
  get_system_info: () => requestJson("/api/system-info"),
  open_external_url: async (url) => {
    const raw = String(url || "").trim();
    let parsed = null;
    try { parsed = new URL(raw); } catch (_e) { parsed = null; }
    const host = parsed ? parsed.hostname.toLowerCase() : "";
    if (!parsed || parsed.protocol !== "https:" || !EXTERNAL_HOSTS.some((h) => host === h || host.endsWith("." + h))) {
      return { ok: false, message: t("api.linkBlocked") };
    }
    window.open(raw, "_blank", "noopener");
    return { ok: true };
  },
  read_clipboard_text: async () => {
    try {
      if (navigator.clipboard && navigator.clipboard.readText) {
        const text = await navigator.clipboard.readText();
        return { ok: true, text: text || "" };
      }
    } catch (_e) {
      return { ok: false, text: "" };
    }
    return post("/api/clipboard/read", {});
  },
  get_update_state: () => requestJson("/api/updates/state"),
  check_for_updates: (manual) => post("/api/updates/check", { manual: manual !== false }),
  cancel_update_download: () => post("/api/updates/cancel", {}),
  download_and_install_update: () => post("/api/updates/download-install", {}),
  start_update_download: () => post("/api/updates/start-download", {}),
  install_update_and_restart: () => post("/api/updates/install-restart", {}),
  set_install_on_exit: (enabled) => post("/api/updates/install-on-exit", { enabled: enabled !== false }),
  get_whats_new: () => requestJson("/api/whats-new"),
  ack_whats_new: () => post("/api/whats-new/ack", {}),
  open_release_page: (url) => post("/api/updates/open-release", { url: url || "" }),
};

export function api() {
  if (httpMode()) return httpFacade;
  return nativeApi();
}
