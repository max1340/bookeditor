/* Транспорт frontend ↔ backend: локальный HTTP/SSE сервер (app.server).
 *
 * В desktop-режиме окно pywebview открывается с http://127.0.0.1:PORT,
 * поэтому весь обмен идёт через REST/SSE. Нативный pywebview-мост
 * остаётся только как fallback для прямого открытия файла (file://)
 * и для нативных ОС-операций, недоступных браузеру.
 */

export function nativeApi() {
  return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
}

function httpMode() {
  return window.location.protocol === "http:" || window.location.protocol === "https:";
}

async function requestJson(url, body) {
  try {
    const res = await fetch(url, {
      method: body === undefined ? "GET" : "POST",
      headers: body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body || {}),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok && data.ok === undefined) data.ok = false;
    return data;
  } catch (_e) {
    return { ok: false, message: "Локальный сервер недоступен" };
  }
}

function post(path, body) {
  return requestJson(path, body === undefined ? {} : body);
}

// SSE-очередь: события копятся и отдаются прежнему poll_events() в progress.js.
let eventsSource = null;
let eventQueue = [];

function ensureEvents() {
  if (eventsSource || typeof EventSource === "undefined") return;
  try {
    eventsSource = new EventSource("/api/events");
    eventsSource.onmessage = (e) => {
      try {
        eventQueue.push(JSON.parse(e.data));
        if (eventQueue.length > 5000) eventQueue.splice(0, eventQueue.length - 5000);
      } catch (_err) {
        return;
      }
    };
  } catch (_e) {
    return;
  }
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
    const finish = (value) => {
      if (settled) return;
      settled = true;
      input.remove();
      resolve(value);
    };
    input.addEventListener("cancel", () => finish({ ok: true, cancelled: true, added: 0 }));
    input.addEventListener("change", async () => {
      const files = Array.from(input.files || []);
      if (!files.length) {
        finish({ ok: true, cancelled: true, added: 0 });
        return;
      }
      const form = new FormData();
      for (const file of files) form.append("files", file);
      try {
        const res = await fetch("/api/books/upload", { method: "POST", body: form });
        finish(await res.json().catch(() => ({ ok: false, message: "Ошибка загрузки файла" })));
      } catch (_e) {
        finish({ ok: false, message: "Локальный сервер недоступен" });
      }
    });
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
  fetch_openrouter_endpoints: fetchOpenRouterEndpointsRequest,
  fetchOpenRouterEndpoints: fetchOpenRouterEndpointsRequest,
  save_provider_config: (provider_id, patch) => post(`/api/providers/${encodeURIComponent(provider_id)}/config`, { patch: patch || {} }),
  select_quick_model: (provider_id, model_id) => post(`/api/providers/${encodeURIComponent(provider_id)}/select-model`, { model: model_id }),
  fetch_provider_models: (provider_id, base_url, api_key) => post(`/api/providers/${encodeURIComponent(provider_id)}/models`, { base_url: base_url || "", api_key: api_key || "" }),
  test_connection: (base_url, api_key, timeout, provider_id) => post("/api/connection/test", { base_url: base_url || "", api_key: api_key || "", timeout: timeout === undefined ? null : timeout, provider_id: provider_id || "" }),
  get_book_dictionary: (item_id) => post("/api/dictionary/book", { item_id: item_id || "" }),
  exclude_book_auto_term: (term, item_id) => post("/api/book/auto-terms/exclude", { term: term || "", item_id: item_id || "" }),
  save_custom_dictionary: (terms) => post("/api/dictionary/custom", { terms: terms || [] }),
  get_cost_estimate: (options) => post("/api/processing/cost-estimate", { options: options || {} }),
  preflight_check: (options) => post("/api/processing/preflight", { options: options || {} }),
  start_processing: (options, force_lxml) => post("/api/processing/start", { options: options || {}, force_lxml: Boolean(force_lxml) }),
  stop_processing: () => post("/api/processing/stop", {}),
  add_paths: (paths) => post("/api/books/add-paths", { paths: paths || [] }),
  pick_files: async () => {
    const res = await post("/api/books/pick-files", {});
    if (res && res.ok === false && res.cancelled && !nativeApi()) return uploadViaInput(false);
    return res;
  },
  pick_folder: async () => {
    const res = await post("/api/books/pick-folder", {});
    if (res && res.ok === false && res.cancelled && !nativeApi()) return uploadViaInput(true);
    return res;
  },
  clear_queue: () => post("/api/queue/clear", {}),
  remove_item: (item_id) => post(`/api/items/${encodeURIComponent(item_id)}/remove`, {}),
  select_item: (item_id) => post(`/api/items/${encodeURIComponent(item_id)}/select`, {}),
  refresh_item_preview: (item_id) => post(`/api/items/${encodeURIComponent(item_id)}/preview/refresh`, {}),
  live_edit_xml: (item_id, editor_xml) => post(`/api/items/${encodeURIComponent(item_id)}/live-xml`, { editor_xml: editor_xml || "" }),
  apply_metadata: (item_id, title, first_name, last_name) => post(`/api/items/${encodeURIComponent(item_id)}/metadata`, { title, first_name, last_name }),
  edit_paragraph: (item_id, p_idx, new_text) => post(`/api/items/${encodeURIComponent(item_id)}/edit-paragraph`, { p_idx, new_text }),
  save_item_edits: (item_id, editor_xml, save_mode) => post(`/api/items/${encodeURIComponent(item_id)}/save`, { editor_xml: editor_xml === undefined ? null : editor_xml, save_mode: save_mode || "sidecar" }),
  revert_item_edits: (item_id) => post(`/api/items/${encodeURIComponent(item_id)}/revert`, {}),
  discard_item_checkpoint: (item_id) => post(`/api/items/${encodeURIComponent(item_id)}/checkpoint/discard`, {}),
  set_edit_decision: (item_id, edit_id, decision) => post(`/api/items/${encodeURIComponent(item_id)}/edits/decision`, { edit_id, decision }),
  set_edits_decision_bulk: (item_id, edit_ids, decision) => post(`/api/items/${encodeURIComponent(item_id)}/edits/bulk`, { edit_ids: edit_ids || [], decision }),
  accept_edits_batch: (item_id, edit_ids, decision) => post(`/api/items/${encodeURIComponent(item_id)}/edits/batch`, { edit_ids: edit_ids || [], decision: decision || "accepted" }),
  accept_category: (item_id, category_key, decision, pending_only) => post(`/api/items/${encodeURIComponent(item_id)}/edits/category`, { category_key, decision: decision || "accepted", pending_only: Boolean(pending_only) }),
  accept_all_pending: (item_id, filter_kind, query) => post(`/api/items/${encodeURIComponent(item_id)}/edits/accept-all`, { filter_kind: filter_kind || "all", query: query || "" }),
  accept_confident_edits: (item_id) => post(`/api/items/${encodeURIComponent(item_id)}/edits/accept-confident`, {}),
  restore_decisions_batch: (item_id, prev_decisions) => post(`/api/items/${encodeURIComponent(item_id)}/edits/restore`, { prev_decisions: prev_decisions || null }),
  set_group_decision: (item_id, chapter, decision) => post(`/api/items/${encodeURIComponent(item_id)}/edits/group`, { chapter, decision }),
  get_library: () => requestJson("/api/library"),
  pick_library_dir: () => post("/api/library/pick-dir", {}),
  open_library_root: () => post("/api/library/open-root", {}),
  open_library_book_folder: (entry_id) => post(`/api/library/${encodeURIComponent(entry_id)}/open-folder`, {}),
  open_library_book_file: (entry_id) => post(`/api/library/${encodeURIComponent(entry_id)}/open-file`, {}),
  open_from_library: (entry_id, options) => post(`/api/library/${encodeURIComponent(entry_id)}/open`, { review_only: Boolean(options && options.review_only) }),
  remove_library_entry: (entry_id) => post(`/api/library/${encodeURIComponent(entry_id)}/remove`, {}),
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
      return { ok: false, message: "Ссылка не разрешена" };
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
  open_release_page: (url) => post("/api/updates/open-release", { url: url || "" }),
};

export function api() {
  if (httpMode()) return httpFacade;
  return nativeApi();
}
