/* Модуль state.js — выделен из прежнего app.js без изменения поведения (no build step). */
"use strict";

export const SVG_BOOK_SM = '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v20H6.5a2.5 2.5 0 0 1 0-5H20"/></svg>';

export const SVG_X_SM = '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>';

export const SVG_X_XS = '<svg viewBox="0 0 24 24" width="11" height="11" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>';

export const SVG_CHECK_XS = '<svg viewBox="0 0 24 24" width="10" height="10" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>';

export const SVG_CHECK_SM = '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>';

export const SVG_CHEVRON = '<svg class="chev-icon" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>';

export const SVG_ALERT = '<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><path d="M12 9v4"/><path d="M12 17h.01"/></svg>';

export const SVG_PLAY = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><polygon points="6 3 20 12 6 21 6 3"/></svg>';

export const SVG_SPINNER = '<svg class="spin-svg" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M21 12a9 9 0 1 1-6.219-8.56"/></svg>';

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
    settings_version: 2,
    save_mode: "library",
    library_dir: "",
    backup_source: true,
    openrouter_provider: "",
    openrouter_provider_name: "",
    openrouter_allow_fallbacks: false,
  },
  presets: [],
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
  libFilter: "all",
  libQuery: "",
  collapsedLibAuthors: new Set(),
  activeId: null,
  activePreview: null,
  runItemId: null,
  runPreview: null,
  activeTab: "edits",
  editFilter: "all",
  editQuery: "",
  editsGrouping: "type",
  editsVisibleLimit: 50,
  collapsedChapters: new Set(),
  collapsedTypeGroups: new Set(),
  expandedTypeGroups: new Set(),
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
  checkpointAction: "resume",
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
  xmlDirty: false,
  xmlUserEdited: false,
  readerDirty: false,
  editsDirty: false,
  logDirty: false,
  rafProcTelemetry: 0,
  rafLivePreview: 0,
  rafLogs: 0,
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

export function resetProcTelemetry(keepOverallPct = false) {
  const prevBase = keepOverallPct && state.procTelemetry ? state.procTelemetry.basePctExact : 0;
  const prevDisp = keepOverallPct && state.procTelemetry ? state.procTelemetry.displayPctExact : 0;
  const prevUsage = keepOverallPct && state.procTelemetry ? state.procTelemetry.usage : null;
  const fresh = createEmptyProcTelemetry();
  fresh.basePctExact = prevBase;
  fresh.displayPctExact = prevDisp;
  fresh.usage = prevUsage;
  state.procTelemetry = fresh;
}
