/* Модуль state.js — выделен из прежнего app.js без изменения поведения (no build step). */
"use strict";

import { icon } from "./icons.js";

/* Иконки теперь собираются в icons.js; имена констант сохранены для совместимости импортов. */
export const SVG_BOOK_SM = icon("book", "xs");

export const SVG_X_SM = icon("close", "sm");

export const SVG_X_XS = icon("close", "xs");

export const SVG_CHECK_XS = icon("check", "xs");

export const SVG_CHECK_SM = icon("check", "xs");

export const SVG_CHEVRON = icon("chevron-down", "sm", "chev-icon");

export const SVG_ALERT = icon("alert", "lg");

export const SVG_PLAY = icon("play", "sm");

export const SVG_SPINNER = icon("spinner", "sm", "spin-svg");


export const MAX_LOG_ENTRIES = 200;

export const state = {
  settings: {
    active_provider: "local",
    providers: {},
    base_url: "http://127.0.0.1:1337/v1",
    api_key: "",
    model: "",
    use_ai: true,
    timeout: 120,
    batch_size: 0,
    batch_char_budget: 0,
    auto_connect: true,
    fast_no_think: true,
    proofread_mode: "smart",
    verify_review_edits: true,
    ai_concurrency: 0,
    max_parallel_books: 1,
    settings_version: 3,
    save_mode: "library",
    output_format: "fb2",
    library_dir: "",
    library_view: "list",
    backup_source: true,
    epub_native: true,
    notify_on_finish: true,
    notify_sound: false,
    metadata_review_on_save: "unverified",
    metadata_write_to_file: true,
    auto_audit_queue_metadata: true,
    auto_normalize_authors: false,
    metadata_web_lookup: true,
    ui_lang: "ru",
    openrouter_provider: "",
    openrouter_provider_name: "",
    openrouter_allow_fallbacks: false,
  },
  presets: [],
  // Форматы результата, которые умеет записывать эта сборка: [{id, label, ext, hint}]
  canPickExportFolder: false,
  outputFormats: [
    { id: "fb2", label: "FB2", ext: ".fb2", hint: "родной формат приложения" },
  ],
  providerDefs: [],
  models: [],
  modelsMeta: [],
  activePricing: null,
  settingsTab: "providers",
  editingProvider: "local",
  draftProviders: {},
  quickSwitcherOpen: false,
  quickProvider: "local",
  quickModelQuery: "",
  settingsModelQuery: "",
  settingsModelDropdownOpen: false,
  openrouterEndpoints: [],
  openrouterEndpointsModel: "",
  openrouterEndpointsCache: {},
  openrouterEndpointsLoading: false,
  openrouterEndpointsError: "",
  openrouterProvider: "",
  openrouterAllowFallbacks: false,
  settingsDictAutoNames: [],
  settingsDictExcludedTerms: [],
  settingsDictAutoQuery: "",
  settingsCustomDictTerms: [],
  connection: { connected: false, kind: "idle", message: "Не проверено", model: "", provider_id: "local" },
  queue: [],
  library: [],
  libraryOpen: false,
  libGrouping: "author",
  authorSuggestions: 0, // сколько пар «похоже на одного автора» нашёл сервер
  tidyBannerDismissed: false,
  libView: "list",
  libWasProcessing: new Set(),
  libJustDone: new Map(),
  libShelfShown: false,
  libSig: "",
  libForceFlip: false,
  libFilter: "all",
  libQuery: "",
  collapsedLibAuthors: new Set(),
  pendingLibRemove: new Set(),
  activeId: null,
  activePreview: null,
  runItemId: null,
  activeRunIds: [],
  runPreview: null,
  runPreviewsById: Object.create(null),
  procTelemetryById: Object.create(null),
  activeTab: "edits",
  editFilter: "all",
  editQuery: "",
  editsGrouping: "type",
  editsVisibleLimit: 50,
  collapsedChapters: new Set(),
  collapsedTypeGroups: new Set(),
  expandedTypeGroups: new Set(),
  expandedChapters: new Set(),
  expandedTypes: new Set(),
  checkedQueueIds: new Set(),
  knownQueueIds: new Set(),
  prevQueueStatuses: new Map(),
  queueSelectMode: false,
  queueCollapsed: new Set(["done"]), // свёрнутые группы очереди (настройка queue_collapsed_groups)
  queueSort: "auto", // "auto" — по статусу, "added" — как добавлено (настройка queue_sort)
  runPctServer: null, // общий процент запуска по данным бэкенда (run_pct), null — считаем по книгам
  itemStageById: Object.create(null), // подпись текущего этапа по id книги (для поповера)
  runPct: 0, // общий процент запуска (все книги); процент одной книги — state.lastPct / item_pct
  rateLimitIds: new Set(), // книги, которые сейчас ждут снятия лимита провайдера (HTTP 429)
  runPopoverOpen: false,
  logFilter: "all",
  logLines: [],
  logEntries: [],
  bookMode: "compare",
  bookScope: "all",
  activeChangePos: -1,
  xmlMode: "split",
  saveMode: "library",
  preset: "fast",
  workspaceForceReview: false,
  lastRunResult: null,
  preflightOptions: null,
  outputDraft: null,
  procView: "card",
  procDetailsOpen: false,
  procTelemetry: null,
  telStagesOpen: false,
  lastPct: 0,
  running: false,
  keyVisible: false,
  pollTimer: null,
  clockTimer: null,
  runStartedAtMs: 0,
  etaAnchorSec: null,
  etaAnchorMs: 0,
  etaText: "расчёт…",
  xmlDebounce: null,
  xmlRequest: null,
  xmlDirty: false,
  xmlUserEdited: false,
  readerDirty: false,
  editsDirty: false,
  logDirty: false,
  rafProcTelemetry: 0,
  rafLivePreview: 0,
  rafLogs: 0,
  importBatches: new Map(),
  completedImportBatches: new Set(),
  importLiveLastMsg: "",
};

export const $ = (id) => document.getElementById(id);

export function createEmptyProcTelemetry() {
  return {
    stageId: "",
    stageLabel: "",
    batchIdx: 0,
    batchTotal: 0,
    parasDone: 0,
    parasInBatch: 0,
    parasTotal: 0,
    chapter: "",
    phase: "idle",
    phaseDetail: "",
    phaseStartedAtMs: 0,
    tokens: 0,
    tokPerSec: 0,
    reqElapsedSec: 0,
    basePctExact: 0,
    nextBatchPctExact: 0,
    displayPctExact: 0,
    guardRejected: 0,
    lastEdit: null,
    lastRenderedEditId: "",
    acceptedCount: 0,
    reviewCount: 0,
    liveGroupCounts: Object.create(null),
    usage: null,
  };
}

// Процент всегда считается по текущей книге и начинается с нуля; между книгами
// очереди переносится только расход (usage).
export function resetProcTelemetry(keepUsage = false) {
  const prevUsage = keepUsage && state.procTelemetry ? state.procTelemetry.usage : null;
  const fresh = createEmptyProcTelemetry();
  fresh.usage = prevUsage;
  state.procTelemetry = fresh;
}
