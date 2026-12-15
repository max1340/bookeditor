/* Модуль main.js — выделен из прежнего app.js без изменения поведения (no build step). */
"use strict";

import { $, state } from "./state.js";
import { computeBookInitials, escapeHtml, formatCostUsdShort, formatEtaRu, formatFileSize, formatLibDate, formatShortModelName, formatUsageDetailedRu, normalizeAuthorDisplay, normalizeDateMs, pluralRu } from "./utils.js";
import { api, isConnectionLost, nativeApi, setConnectionListener } from "./api.js";
import { TERMS, formatNumberRu } from "./messages.js";
import { icon } from "./icons.js";
import { applyCompletedStages, applyDoneBookStepper, pollEvents, renderCoverTileHtml, renderProcLivePreview, renderProcTelemetry, renderResultScreen, resetStepper, restoreResumePayload, setPollRate, setProcView, setRunningUI, setStageState, syncIdleStepper, syncResumePreviewDisplay, tickRunClock, updateCounters } from "./progress.js";
import { applyPreviewPayload, clearPreview, getNormalizedLogEntries, handleAcceptAll, handleAcceptConfident, initSplitter, navigateChange, renderDiffLines, renderEditsFeed, renderLogs, renderQueue, retryFailedPreview, setBookMode, setBookScope, setXmlMode, switchTab, syncXmlGutter, syncXmlHighlight, updateEditFilterCounts, updateSearchUI, updateTabIndicator } from "./review.js";
import { addCustomDictTerms, buildBookStatsFromLibraryEntry, closeBookStatsModal, closeGuideModal, closeSettingsModal, copyBookStatsReport, copyPlainText, currentRunOptions, excludeAutoDictTerm, getActiveBookStats, handleRunClick, loadOpenRouterEndpoints, openBookStatsModal, openGuideModal, openSettingsModal, refreshCostEstimate, refreshOpenRouterProviders, renderAutoDictPills, renderCustomDictTags, renderHeaderAiStatus, renderModelSwitcher, renderSettingsModelOptions, saveSettingsFromModal, selectSettingsModel, selectSettingsProvider, setGuideTab, setOpenRouterAllowFallbacks, setOpenRouterProvider, setSettingsTab, testSettingsConnection, toggleKeyHelp, toggleModelSwitcher, toggleSettingsModelDropdown, updateStatsButtonVisibility } from "./settings.js";
import { initUpdateUi } from "./updater.js";

function debounce(fn, wait) {
  let timer = null;
  const wrapped = (...args) => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => {
      timer = null;
      fn(...args);
    }, wait);
  };
  wrapped.cancel = () => {
    if (timer) {
      clearTimeout(timer);
      timer = null;
    }
  };
  return wrapped;
}

// Поиск по списку правок и библиотеке не перерисовывает DOM на каждый символ.
const scheduleEditSearchRender = debounce(renderEditsFeed, 150);
const scheduleLibSearchRender = debounce(renderLibraryShelf, 150);

export function applyPreset(presetId, syncCheckboxes = true) {
  const clean = (presetId === "full" || presetId === "typo" || presetId === "custom") ? presetId : "fast";
  state.preset = clean;
  document.querySelectorAll("[data-preset]").forEach((btn) => {
    btn.classList.toggle("is-active", btn.dataset.preset === clean);
  });
  if ($("preset-custom-badge")) {
    $("preset-custom-badge").classList.toggle("hidden", clean !== "custom");
  }
  if (!syncCheckboxes || clean === "custom") return;

  state.settings.use_ai = clean !== "typo";
  if (clean === "typo") {
    $("chk-encoding").checked = true;
    $("chk-structure").checked = true;
    $("chk-typography").checked = true;
  } else if (clean === "full") {
    $("chk-encoding").checked = true;
    $("chk-structure").checked = true;
    $("chk-typography").checked = true;
    $("chk-ai-meta").checked = true;
    $("chk-ai-headings").checked = true;
    $("chk-ai-ocr").checked = true;
    $("chk-ai-proofread").checked = true;
    setProofreadMode("full", false);
  } else {
    $("chk-encoding").checked = true;
    $("chk-structure").checked = true;
    $("chk-typography").checked = true;
    $("chk-ai-meta").checked = true;
    $("chk-ai-headings").checked = true;
    $("chk-ai-ocr").checked = false;
    $("chk-ai-proofread").checked = true;
    setProofreadMode("smart", false);
  }
  renderHeaderAiStatus();
  syncIdleStepper();
  if (api()) {
    api().save_settings({
      use_ai: state.settings.use_ai,
      proofread_mode: state.settings.proofread_mode,
    });
  }
}

export function updateRunButtonLabel() {
  if (state.running) return;
  const activeQ = state.queue.find((x) => x.id === state.activeId)
    || state.queue.find((x) => x.status === "stopped" || x.has_checkpoint)
    || state.queue[0];
  if (activeQ && (activeQ.status === "stopped" || activeQ.has_checkpoint)) {
    const pct = Math.max(0, Math.min(99, Number(activeQ.checkpoint_pct || 0)));
    const failedItem = activeQ.status === "error";
    $("btn-run-label").textContent = failedItem
      ? (pct > 0 ? `Повторить с ${pct}%` : "Повторить обработку")
      : (pct > 0 ? `Продолжить с ${pct}%` : "Продолжить обработку");
  } else {
    $("btn-run-label").textContent = "Запустить обработку";
  }
}

export function setSaveMode(mode, persist = false) {
  const clean = (mode === "sidecar" || mode === "overwrite") ? mode : "library";
  state.saveMode = clean;
  const grp = $("save-mode-group");
  if (grp) {
    grp.classList.toggle("is-sidecar", clean === "sidecar");
    grp.classList.toggle("is-overwrite", clean === "overwrite");
  }
  const btns = {
    library: $("save-library"),
    sidecar: $("save-sidecar"),
    overwrite: $("save-overwrite"),
  };
  Object.entries(btns).forEach(([k, btn]) => {
    if (!btn) return;
    const active = k === clean;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-checked", String(active));
  });
  const hintEl = $("save-mode-hint");
  if (hintEl) {
    const hints = {
      library: "Готовая книга сохранится в папку библиотеки (Автор / Название), оригинал скопируется в backup.",
      sidecar: "Новый файл сохранится рядом с исходной книгой с суффиксом _fixed.fb2.",
      overwrite: "Исходный файл будет обновлён на месте, а старая версия сохранится в копию .bak.",
    };
    hintEl.textContent = hints[clean] || "";
  }
  if (persist && api()) {
    api().save_settings({ save_mode: clean });
  }
}

export function updateLibraryDirLabels() {
  const full = String((state.settings && state.settings.library_dir) || "").trim();
  if ($("set-library-dir") && document.activeElement !== $("set-library-dir")) {
    $("set-library-dir").value = full;
  }
}

export async function refreshLibraryQuiet() {
  if (!api() || !api().get_library) return;
  try {
    const res = await api().get_library();
    if (res && res.ok && Array.isArray(res.library)) {
      state.library = res.library;
      if (res.library_dir && state.settings) {
        state.settings.library_dir = res.library_dir;
        updateLibraryDirLabels();
      }
      renderLibraryShelf();
    }
  } catch (_e) {
    // Игнорируем фоновую ошибку обновления полки
  }
}

export async function pickLibraryDir() {
  if (!api() || !api().pick_library_dir) return;
  const res = await api().pick_library_dir();
  if (res && !res.cancelled && res.ok) {
    if (res.settings) state.settings = res.settings;
    else if (res.library_dir && state.settings) state.settings.library_dir = res.library_dir;
    updateLibraryDirLabels();
    await refreshLibraryQuiet();
    showToast("Папка библиотеки обновлена", "ok");
  }
}

export function renderLibraryCardHtml(e) {
  const authorDisplay = normalizeAuthorDisplay(e.author_display || e.author);
  const coverHtml = e.cover_url
    ? `<img src="${escapeHtml(e.cover_url)}" alt="">`
    : `<span>${escapeHtml(computeBookInitials(e.title, authorDisplay, e.source_path))}</span>${e.ext ? `<span class="lib-cover-ext">${escapeHtml(String(e.ext).toUpperCase())}</span>` : ""}`;
  const metaParts = [
    String(e.ext || "").toUpperCase(),
    formatFileSize(e.size_bytes),
    formatLibDate(e.updated_at),
  ].filter(Boolean);
  const pct = Math.max(0, Math.min(100, Math.round(Number(e.checkpoint_pct || 0))));
  const procPct = Math.max(0, Math.min(100, Math.round(Number(e.processing_pct || 0))));
  const pendingN = Number(e.pending_review_count || 0);
  const acceptedN = Number(e.accepted_count || 0);
  const fileSaved = Boolean(e.file_saved || e.output_exists);
  const unsaved = Boolean(e.unsaved);
  const savedCurrent = Boolean(e.saved_current || (fileSaved && !unsaved));
  const isProcessing = Boolean(e.is_processing);
  const isPaused = !isProcessing && e.status !== "done" && e.status !== "error";

  const badges = [];
  if (isProcessing) {
    badges.push(`<span class="lib-status-pill is-processing">В работе · ${procPct}%</span>`);
  } else if (e.status === "done") {
    if (pendingN > 0) {
      badges.push(`<span class="lib-status-pill is-review">Проверить: ${pendingN}</span>`);
    } else {
      badges.push(`<span class="lib-status-pill is-done">${icon("check", "xs")} Готово</span>`);
    }
  } else if (e.status === "error") {
    badges.push('<span class="lib-status-pill is-err">Ошибка</span>');
    if (pendingN > 0) {
      badges.push(`<span class="lib-status-pill is-review">Проверить: ${pendingN}</span>`);
    }
  } else {
    badges.push(`<span class="lib-status-pill is-warn">На паузе · ${pct}%</span>`);
    if (pendingN > 0) {
      badges.push(`<span class="lib-status-pill is-review">Проверить: ${pendingN}</span>`);
    }
  }
  if (savedCurrent) {
    badges.push('<span class="lib-status-pill is-saved" title="Файл на диске содержит все текущие решения">Сохранено</span>');
  } else if (fileSaved && unsaved) {
    badges.push('<span class="lib-status-pill is-unsaved" title="Есть решения, которых ещё нет в файле на диске">Не сохранено</span>');
  }
  if (pendingN === 0 && acceptedN > 0) {
    badges.push(`<span class="lib-status-pill">Правок: ${acceptedN}</span>`);
  }
  if (e.backup_exists) {
    badges.push('<span class="lib-status-pill" title="Исходный файл сохранён в резервной копии">Копия</span>');
  }
  const usage = e.ai_usage;
  if (usage && Number(usage.total_tokens || 0) > 0) {
    const cost = usage.cost_usd;
    if (usage.is_local || (cost != null && Number(cost) <= 0)) {
      badges.push(
        '<span class="lib-status-pill" title="Обработка без оплаты: локальная модель или бесплатный тариф">Бесплатно</span>'
      );
    } else if (cost != null) {
      badges.push(
        `<span class="lib-status-pill" title="${escapeHtml(formatUsageDetailedRu(usage))}">${escapeHtml(formatCostUsdShort(cost, false))}</span>`
      );
    }
  }
  if (e.missing_files) {
    badges.push('<span class="lib-status-pill is-err" title="Книга не найдена по прежнему пути">Файл не найден</span>');
  }

  let mainAction = "open";
  let mainLabel = pendingN > 0 ? `Проверить (${pendingN})` : "Открыть правки";
  let secondaryAction = "";
  let secondaryLabel = "";
  if (isProcessing) {
    mainAction = "return";
    mainLabel = "К ходу работы";
  } else if (isPaused) {
    mainAction = "resume";
    mainLabel = "Продолжить";
    secondaryAction = "open";
    secondaryLabel = "Правки";
  }

  const removeTitle = isProcessing
    ? "Нельзя убрать книгу с полки, пока она обрабатывается"
    : "Убрать с полки (файлы на диске не удаляются)";
  const removeDisabled = isProcessing ? " disabled" : "";
  const secondaryBtn = secondaryAction
    ? `<button class="btn btn-secondary btn-xs btn-lib-secondary" type="button" data-lib-action="${secondaryAction}" aria-label="${escapeHtml(secondaryLabel)}">${escapeHtml(secondaryLabel)}</button>`
    : "";
  const folderLabel = isPaused ? "Папка" : "Папка книги";

  return `
    <article class="lib-card${isProcessing ? " is-processing" : ""}" data-lib-id="${escapeHtml(e.id)}">
      <div class="lib-card-top">
        <div class="lib-card-cover" aria-hidden="true">${coverHtml}</div>
        <div class="lib-card-info">
          <h3 class="lib-card-title" title="${escapeHtml(e.title || "")}">${escapeHtml(e.title || "Без названия")}</h3>
          <div class="lib-card-meta">${escapeHtml(metaParts.join(" · "))}</div>
          <div class="lib-card-badges">${badges.join("")}</div>
        </div>
        <button class="btn btn-ghost btn-xs lib-card-remove" type="button" data-lib-action="remove"${removeDisabled} aria-label="Убрать книгу с полки" title="${escapeHtml(removeTitle)}">
          ${icon("close", "md")}
        </button>
      </div>
      <div class="lib-card-actions${isPaused ? " is-paused" : ""}">
        <button class="btn btn-primary btn-xs btn-lib-main" type="button" data-lib-action="${mainAction}" aria-label="${escapeHtml(mainLabel)}">${escapeHtml(mainLabel)}</button>
        ${secondaryBtn}
        <button class="btn btn-secondary btn-xs" type="button" data-lib-action="folder" title="Открыть папку конкретной книги" aria-label="Открыть папку книги">${escapeHtml(folderLabel)}</button>
        <button class="btn btn-ghost btn-xs" type="button" data-lib-action="file" title="Открыть файл книги" aria-label="Открыть файл книги">Файл</button>
        <button class="btn btn-ghost btn-xs lib-card-stats" type="button" data-lib-action="stats" aria-label="Статистика обработки книги" title="Статистика обработки книги">
          ${icon("stats", "md")}
        </button>
      </div>
    </article>
  `;
}

export function renderLibraryShelf() {
  const items = Array.isArray(state.library) ? state.library : [];
  if ($("header-lib-count")) {
    $("header-lib-count").textContent = String(items.length);
  }
  const hero = $("workspace-empty-hero");
  const shelf = $("library-shelf-section");
  const grid = $("lib-grid");
  if (hero) hero.classList.toggle("has-library", items.length > 0);
  if (shelf) shelf.classList.toggle("hidden", items.length === 0);
  if (!items.length || !grid) {
    if (grid) grid.innerHTML = "";
    return;
  }

  if ($("lib-group-modes")) {
    $("lib-group-modes").querySelectorAll("[data-lib-group]").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.libGroup === state.libGrouping);
    });
  }

  let cntDone = 0;
  let cntStopped = 0;
  let cntReview = 0;
  for (const item of items) {
    const pending = Number(item.pending_review_count || 0);
    if (item.status === "done" && pending === 0) cntDone += 1;
    else if (item.status !== "done") cntStopped += 1;
    if (pending > 0) cntReview += 1;
  }
  const filterLabels = {
    all: `Все (${items.length})`,
    done: `Готовые (${cntDone})`,
    stopped: `На паузе (${cntStopped})`,
    review: `Проверить (${cntReview})`,
  };
  if ($("lib-filters")) {
    $("lib-filters").querySelectorAll("[data-lib-filter]").forEach((btn) => {
      const key = btn.dataset.libFilter;
      if (filterLabels[key]) btn.textContent = filterLabels[key];
      btn.classList.toggle("is-active", key === state.libFilter);
    });
  }
  if ($("lib-search") && document.activeElement !== $("lib-search")) {
    $("lib-search").value = state.libQuery || "";
  }

  const q = String(state.libQuery || "").trim().toLowerCase();
  const filtered = items.filter((e) => {
    if (state.libFilter === "done" && (e.status !== "done" || Number(e.pending_review_count || 0) > 0)) return false;
    if (state.libFilter === "stopped" && e.status === "done") return false;
    if (state.libFilter === "review" && Number(e.pending_review_count || 0) <= 0) return false;
    if (q) {
      const hay = `${e.title || ""} ${e.author || ""} ${e.author_display || ""} ${e.source_path || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  if (!filtered.length) {
    grid.innerHTML = '<div class="lib-empty-filtered">Книги не найдены. Измените фильтр или поисковый запрос.</div>';
    return;
  }

  if (state.libGrouping === "recent") {
    const sorted = [...filtered].sort(
      (a, b) => (normalizeDateMs(b.updated_at) || 0) - (normalizeDateMs(a.updated_at) || 0)
    );
    grid.innerHTML = `<div class="lib-cards-grid">${sorted.map(renderLibraryCardHtml).join("")}</div>`;
    return;
  }

  const groups = new Map();
  for (const item of filtered) {
    const author = normalizeAuthorDisplay(item.author_display || item.author);
    if (!groups.has(author)) groups.set(author, []);
    groups.get(author).push(item);
  }
  const authors = Array.from(groups.keys()).sort((a, b) => {
    if (a === "Без автора") return 1;
    if (b === "Без автора") return -1;
    return a.localeCompare(b, "ru");
  });

  grid.innerHTML = authors.map((author) => {
    const groupItems = groups.get(author) || [];
    const collapsed = state.collapsedLibAuthors.has(author);
    return `
      <div class="lib-author-group ${collapsed ? "is-collapsed" : ""}" data-lib-author="${escapeHtml(author)}">
        <button class="lib-author-head" type="button" data-lib-toggle-author="${escapeHtml(author)}" aria-expanded="${String(!collapsed)}">
          <span class="lib-author-name">
            ${icon("chevron-down", "sm", "lib-author-chev")}
            <span>${escapeHtml(author)}</span>
          </span>
          <span class="lib-author-count">${groupItems.length}</span>
        </button>
        <div class="lib-cards-grid">${groupItems.map(renderLibraryCardHtml).join("")}</div>
      </div>
    `;
  }).join("");
}

export async function openLibraryBook(entryId, options = {}) {
  if (!api() || !api().open_from_library || !entryId) return;
  const reviewOnly = Boolean(state.running && options.reviewOnly !== false);
  const res = await api().open_from_library(entryId, { review_only: reviewOnly });
  if (!res || !res.ok) {
    showToast((res && res.message) || "Не удалось открыть книгу из библиотеки", "warn");
    await refreshLibraryQuiet();
    return;
  }
  state.libraryOpen = false;
  if (reviewOnly) {
    const serverQueue = Array.isArray(res.queue) ? res.queue : [];
    const detached = (state.queue || []).filter(
      (x) => x && x._detached_review && !serverQueue.some((y) => y && y.id === x.id)
    );
    const nextQueue = [...serverQueue, ...detached];
    const reviewItem = res.review_item || null;
    if (reviewItem) {
      const idx = nextQueue.findIndex((x) => x && x.id === reviewItem.id);
      const merged = { ...(idx >= 0 ? nextQueue[idx] : {}), ...reviewItem, _detached_review: true };
      if (idx >= 0) nextQueue[idx] = merged;
      else nextQueue.push(merged);
      state.activeId = reviewItem.id;
    } else {
      state.activeId = res.active_id || state.activeId;
    }
    state.queue = nextQueue;
    state.runPreview = state.runPreview || state.activePreview;
  } else {
    state.queue = res.queue || [];
    state.activeId = res.active_id || null;
    state.runItemId = null;
    state.runPreview = null;
  }
  state.lastRunResult = null;
  state.workspaceForceReview = true;
  state.collapsedChapters.clear();
  state.editsVisibleLimit = 50;
  renderQueue();
  if (res.preview && res.preview.ok) {
    applyPreviewPayload(res.preview);
    syncResumePreviewDisplay(res.preview, res.preview.id || state.activeId);
  } else {
    clearPreview(false);
  }
  switchTab("edits");
  updateRunButtonLabel();
  updateWorkspaceVisibility();
  syncActiveBookHeader();
  showToast(
    reviewOnly
      ? "Открыта другая книга — обработка продолжается в фоне"
      : (res.open_mode === "resume" ? "Книга открыта — можно продолжить" : "Открыто из библиотеки"),
    "ok"
  );
  return res;
}

export function renderRunningReturnPill() {
  const btn = $("btn-return-processing");
  if (!btn) return;
  const runningId = state.runItemId;
  const active = Boolean(state.running && runningId);
  const showingRun = Boolean(active && !state.libraryOpen && state.activeId === runningId);
  const show = Boolean(active && !showingRun);
  btn.classList.toggle("hidden", !show);
  if (!show) return;
  const pct = Math.max(0, Math.min(100, Math.round(Number(state.lastPct || 0))));
  btn.textContent = `● В работе · ${pct}%`;
  btn.title = "Вернуться к текущей обработке и правкам по ходу";
}

export async function returnToProcessing() {
  if (!state.runItemId) return;
  const runId = state.runItemId;
  state.libraryOpen = false;
  state.activeId = runId;
  state.workspaceForceReview = false;
  if (state.runPreview) state.activePreview = state.runPreview;
  renderQueue();
  updateWorkspaceVisibility();
  syncActiveBookHeader();
  try {
    if (api() && api().select_item) {
      const res = await api().select_item(runId);
      if (res && res.ok && state.activeId === runId) {
        state.runPreview = res;
        state.activePreview = res;
        applyPreviewPayload(res);
        syncResumePreviewDisplay(res, runId);
        renderQueue();
        updateWorkspaceVisibility();
        syncActiveBookHeader();
      }
    }
  } catch (_e) { /* текущая лента уже восстановлена из runPreview */ }
}

export function updateWorkspaceVisibility() {
  const hasBooks = state.queue.length > 0 || Boolean(state.activePreview);
  const activeQ = state.queue.find((x) => x.id === state.activeId);
  const showingRun = Boolean(state.running && state.runItemId && state.activeId === state.runItemId);
  let mode = "empty";
  if (state.libraryOpen) {
    mode = "empty";
  } else if (!hasBooks) {
    mode = "empty";
  } else if (showingRun) {
    mode = "processing";
  } else if (!state.workspaceForceReview && state.lastRunResult && (!activeQ || !state.lastRunResult.itemId || state.lastRunResult.itemId === activeQ.id)) {
    mode = "result";
  } else if (!state.workspaceForceReview && activeQ && activeQ.status === "done" && state.activePreview && state.activePreview.id === activeQ.id) {
    mode = "result";
  } else {
    mode = "review";
  }

  const heroBox = $("workspace-empty-hero");
  if (heroBox) {
    heroBox.classList.toggle("has-queue", state.queue.length > 0);
    heroBox.classList.toggle("hidden", mode !== "empty");
  }
  if (mode === "empty" && state.libraryDirty) {
    state.libraryDirty = false;
    renderLibraryShelf();
  }
  $("workspace-processing").classList.toggle("hidden", mode !== "processing");
  $("workspace-result").classList.toggle("hidden", mode !== "result");
  $("workspace-active").classList.toggle("hidden", mode !== "review");
  if ($("btn-open-library")) {
    const libShown = mode === "empty" && Array.isArray(state.library) && state.library.length > 0;
    $("btn-open-library").classList.toggle("is-active", libShown || state.libraryOpen);
    $("btn-open-library").setAttribute("aria-pressed", String(Boolean(libShown || state.libraryOpen)));
  }
  $("btn-clear-queue").disabled = state.queue.length === 0 || state.running;
  if (mode === "processing") {
    renderProcLivePreview();
  } else if (mode === "result") {
    renderResultScreen();
  } else if (mode === "review") {
    requestAnimationFrame(updateTabIndicator);
  }
  renderRunningReturnPill();
}

export function syncActiveBookHeader() {
  if (state.running) {
    const saveNowBtnRunning = $("btn-save-now");
    if (saveNowBtnRunning) saveNowBtnRunning.classList.add("hidden");
    $("telemetry-strip").classList.remove("hidden");
    $("tel-progress-wrap").classList.remove("hidden");
    return;
  }

  const activeQ = state.queue.find((x) => x.id === state.activeId);
  const pv = (state.activePreview && activeQ && state.activePreview.id === activeQ.id)
    ? state.activePreview
    : null;
  const hasChanges = Boolean(
    pv && (
      (pv.edits && pv.edits.length > 0)
      || Number(pv.compare_changed || 0) > 0
      || Number(pv.diff_added || 0) > 0
      || Number(pv.diff_removed || 0) > 0
    )
  );
  const canSave = Boolean(activeQ && (activeQ.status === "done" || hasChanges));
  const saveBtn = $("btn-save-book");
  const unsaved = Boolean(pv && pv.unsaved);
  let pendingCount = 0;
  let decidedCount = 0;
  if (pv && Array.isArray(pv.edits)) {
    for (const c of pv.edits) {
      if (!c) continue;
      if (c.decision === "pending") pendingCount += 1;
      else decidedCount += 1;
    }
  } else if (pv) {
    pendingCount = Number(pv.pending_review_count || 0);
  }
  // У кнопки сохранения постоянное место в панели: состав панели не «прыгает».
  saveBtn.classList.remove("hidden");
  saveBtn.disabled = !canSave || !activeQ || state.running;
  saveBtn.setAttribute("aria-disabled", String(saveBtn.disabled));
  saveBtn.classList.toggle("btn-primary", canSave && (unsaved || !pv));
  saveBtn.classList.toggle("btn-secondary", !unsaved && Boolean(pv));
  saveBtn.classList.toggle("is-dirty", unsaved);
  saveBtn.innerHTML = unsaved
    ? "● Сохранить"
    : (pv && canSave ? `Сохранено ${icon("check", "xs")}` : "Сохранить");
  saveBtn.title = !canSave
    ? "Сначала запустите обработку книги"
    : (unsaved ? "Есть правки, которых ещё нет в файле" : "Все правки записаны в файл");
  const saveNowBtn = $("btn-save-now");
  if (saveNowBtn) {
    const showSaveNow = Boolean(activeQ && pv && pendingCount > 0 && decidedCount > 0 && !state.running);
    saveNowBtn.classList.toggle("hidden", !showSaveNow);
    saveNowBtn.disabled = !canSave || !activeQ || state.running;
    saveNowBtn.setAttribute("aria-disabled", String(saveNowBtn.disabled));
    saveNowBtn.title = showSaveNow
      ? "Записать уже принятые правки в итоговый файл, не дожидаясь разбора оставшихся спорных мест"
      : "";
  }
  $("btn-tel-save").classList.add("hidden");
  updateStatsButtonVisibility();

  if (activeQ && (activeQ.status === "stopped" || activeQ.has_checkpoint)) {
    const pct = Math.max(0, Math.min(99, Number(activeQ.checkpoint_pct || 0)));
    $("telemetry-strip").classList.remove("hidden");
    $("tel-dot").className = "tel-dot is-stopped";
    $("tel-title").textContent = activeQ.status === "stopped"
      ? (pct > 0 ? `Приостановлено на ${pct}%` : "Обработка приостановлена")
      : (pct > 0 ? `Можно продолжить с ${pct}%` : "Можно продолжить обработку");
    $("btn-tel-stages").classList.remove("hidden");
    $("tel-pct").textContent = `${pct}%`;
    $("tel-progress-wrap").classList.toggle("hidden", pct <= 0);
    $("tel-progress-bar").style.width = `${pct}%`;
    return;
  }

  if (activeQ && activeQ.status === "done") {
    applyDoneBookStepper({
      status: "done",
      completed_stages: activeQ.completed_stages,
      stage_states: activeQ.stage_states,
      enabled_stages: activeQ.enabled_stages,
    });
    const usedAi = Boolean(activeQ.stats && activeQ.stats.used_ai);
    $("telemetry-strip").classList.remove("hidden");
    $("tel-dot").className = "tel-dot is-done";
    $("tel-title").textContent = usedAi ? "Готово (обработано с ИИ)" : TERMS.scenarioTypoOnlyDone;
    $("btn-tel-stages").classList.remove("hidden");
    $("tel-pct").textContent = "100%";
    $("tel-progress-wrap").classList.add("hidden");
    $("tel-progress-bar").style.width = "100%";
    return;
  }

  if (activeQ && activeQ.status === "error") {
    $("telemetry-strip").classList.remove("hidden");
    $("tel-dot").className = "tel-dot is-stopped";
    $("tel-title").textContent = activeQ.status_label || "Ошибка обработки";
    $("btn-tel-stages").classList.add("hidden");
    $("tel-progress-wrap").classList.add("hidden");
    return;
  }

  $("telemetry-strip").classList.add("hidden");
  $("tel-dot").className = "tel-dot";
  $("tel-title").textContent = "Книга готова к просмотру";
  $("tel-pct").textContent = "0%";
  $("tel-progress-bar").style.width = "0%";
  $("tel-progress-wrap").classList.add("hidden");
  $("tel-stepper-collapse").classList.add("hidden");
  $("btn-tel-stages").setAttribute("aria-expanded", "false");
  syncIdleStepper();
}

const TOAST_KINDS = new Set(["info", "ok", "warn", "error"]);
const TOAST_LIFETIME_MS = { info: 4200, ok: 4200, warn: 6500, error: 0 };

export function showToast(text, kind = "info", action = null) {
  const stack = $("toast-stack");
  const k = TOAST_KINDS.has(kind) ? kind : "info";
  // Пока виден баннер «Нет связи», тот же смысл тостом не дублируем.
  if (isConnectionLost() && /^Нет связи с приложением/.test(String(text || ""))) return;
  const el = document.createElement("div");
  el.className = `toast is-${k}`;
  el.setAttribute("role", k === "error" ? "alert" : "status");
  const msg = document.createElement("span");
  msg.className = "toast-msg";
  msg.textContent = text;
  el.appendChild(msg);
  const dismiss = () => {
    el.style.opacity = "0";
    el.style.transform = "translateY(6px)";
    el.style.transition = "all 180ms ease-out";
    setTimeout(() => el.remove(), 200);
  };
  if (action && action.label && typeof action.onClick === "function") {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "toast-action";
    btn.textContent = action.label;
    btn.addEventListener("click", () => {
      action.onClick();
      el.remove();
    });
    el.appendChild(btn);
  }
  if (k === "error") {
    const close = document.createElement("button");
    close.type = "button";
    close.className = "toast-close";
    close.setAttribute("aria-label", "Закрыть");
    close.innerHTML = icon("close", "sm");
    close.addEventListener("click", dismiss);
    el.appendChild(close);
  }
  stack.appendChild(el);
  let life = TOAST_LIFETIME_MS[k];
  if (life && action) life += 2300;
  if (life) setTimeout(dismiss, life);
}

export function showAlert(text, showSettingsBtn = true) {
  $("alert-text").textContent = text;
  $("btn-alert-settings").classList.toggle("hidden", !showSettingsBtn);
  $("alert-banner").classList.remove("hidden");
}

export function hideAlert() {
  $("alert-banner").classList.add("hidden");
}

// Подсветка XML-синтаксиса (монохромная, быстрая)

export function syncTaskControlsUI() {
  const useAi = Boolean(state.settings.use_ai);
  $("tasks-ai-group").classList.toggle("is-ai-off", !useAi);
  const prEnabled = useAi && $("chk-ai-proofread").checked;
  $("proofread-mode-row").classList.toggle("is-dimmed", !prEnabled);
}

export function setProofreadMode(mode, saveToBackend = false) {
  const clean = mode === "full" ? "full" : "smart";
  state.settings.proofread_mode = clean;
  document.querySelectorAll("#proofread-mode-row [data-pr-mode]").forEach((btn) => {
    btn.classList.toggle("is-active", btn.dataset.prMode === clean);
  });
  if (saveToBackend && api()) {
    api().save_settings({ proofread_mode: clean });
  }
}

export function computeEnabledStagesFromUI() {
  const enabled = ["encoding", "save"];
  if ($("chk-structure").checked || $("chk-typography").checked) {
    enabled.push("structure");
  }
  if (state.settings.use_ai) {
    if ($("chk-ai-meta").checked) enabled.push("metadata");
    if ($("chk-ai-headings").checked) enabled.push("headings");
    if ($("chk-ai-ocr").checked) enabled.push("ocr");
    if ($("chk-ai-proofread").checked) enabled.push("proofread");
  }
  return enabled;
}

// Сбор причин импорта из ответа сервера (issues/errors/rejected_items/skipped_items/warnings).
function collectImportIssues(result) {
  if (!result || typeof result !== "object") return [];
  const raw = [];
  const pushList = (list) => {
    if (!Array.isArray(list)) return;
    for (const item of list) {
      if (item && typeof item === "object") raw.push(item);
    }
  };
  pushList(result.issues);
  pushList(result.errors);
  pushList(result.rejected_items);
  pushList(result.skipped_items);
  pushList(result.warnings);
  const seen = new Set();
  const out = [];
  for (const item of raw) {
    const key = [item.kind, item.name, item.path, item.reason, item.message].join("|");
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(item);
  }
  return out;
}

function buildImportSummary(result) {
  const s = (result && result.summary && typeof result.summary === "object") ? result.summary : {};
  const issues = collectImportIssues(result);
  const countKind = (kind) => issues.filter((it) => String(it.kind || "") === kind).length;
  const num = (value, fallback) => {
    const n = Number(value);
    return Number.isFinite(n) ? n : fallback;
  };
  const added = num(result && result.added, num(s.added, 0));
  const skipped = num(s.skipped, countKind("skipped"));
  const rejected = num(
    s.rejected,
    Array.isArray(result && result.rejected) ? result.rejected.length : countKind("rejected")
  );
  const errors = num(s.errors, countKind("error"));
  const warnings = num(s.warnings, countKind("warning"));
  return { added, skipped, rejected, errors, warnings, issues };
}

// Единая формула импорта: «Добавлено N · не добавлено M» (M = уже есть + отклонено).
function importNotAdded(summary) {
  return Number(summary.skipped || 0) + Number(summary.rejected || 0);
}

function importSummaryLine(summary) {
  const base = TERMS.importSummary(summary.added, importNotAdded(summary));
  return summary.errors ? `${base} · ошибок: ${formatNumberRu(summary.errors)}` : base;
}

// Тост результата импорта: при M > 0 добавляется действие «Подробнее» (открывает отчёт).
function showImportResultToast(res, added, summary, kind = "ok") {
  const notAdded = importNotAdded(summary);
  const text = TERMS.importSummary(added, notAdded);
  if (notAdded > 0 && summary.issues.length) {
    showToast(text, kind, { label: "Подробнее", onClick: () => renderImportReport(res) });
  } else {
    showToast(text, kind);
  }
}

// Отчёт об импорте. Блок встраивается в сайдбар непосредственно над футером запуска,
// поэтому не перекрывает кнопки результата (.res-actions в центре рабочей области) и
// тосты (они по центру верхней панели). Позиция и оформление — в modals.css (.import-report*).
// Тексты — человеческие: item.message / item.hint из каталога сервера; коды причин (reason)
// в интерфейсе не выводятся. Технические данные (item.details.detail) — только в «Подробности».
const IMPORT_GROUPS = [
  ["rejected", "Не добавлено"],
  ["skipped", "Уже есть"],
  ["error", "Ошибка"],
  ["warning", "Замечание"],
];

function importGroupKey(item) {
  const kind = String((item && item.kind) || "error");
  return IMPORT_GROUPS.some(([key]) => key === kind) ? kind : "error";
}

function importItemFallback(kind) {
  if (kind === "skipped") return "Книга уже есть.";
  if (kind === "rejected") return "Файл не добавлен.";
  if (kind === "warning") return "Есть замечание по файлу.";
  return "Не удалось обработать файл.";
}

// Открывает библиотеку и подсвечивает карточку книги, которая уже там есть.
function openLibraryForImportItem(item, box) {
  if (box) box.remove();
  state.libraryOpen = true;
  if (state.libQuery) {
    state.libQuery = "";
    if ($("lib-search")) $("lib-search").value = "";
  }
  updateWorkspaceVisibility();
  renderLibraryShelf();
  const norm = (value) => String(value || "").replace(/\\/g, "/").toLowerCase();
  const itemPath = norm(item.path);
  const itemName = norm(item.name || String(item.path || "").split(/[\\/]/).pop());
  const entries = Array.isArray(state.library) ? state.library : [];
  const hit = entries.find((e) => itemPath && norm(e.source_path) === itemPath)
    || entries.find((e) => itemName && norm(e.source_path).split("/").pop() === itemName);
  const card = hit ? document.querySelector(`.lib-card[data-lib-id="${CSS.escape(hit.id)}"]`) : null;
  if (card) {
    card.classList.add("is-flash");
    setTimeout(() => card.classList.remove("is-flash"), 2400);
  }
  const target = card || $("library-shelf-section");
  if (target && typeof target.scrollIntoView === "function") {
    target.scrollIntoView({ behavior: "smooth", block: "center" });
  }
}

function buildImportReportItem(item, box) {
  const li = document.createElement("li");
  li.className = "import-report__item";
  li.dataset.kind = importGroupKey(item);

  const name = document.createElement("span");
  name.className = "import-report__name";
  name.textContent = item.name || item.path || "Без названия";
  li.appendChild(name);

  const message = document.createElement("p");
  message.className = "import-report__message";
  message.textContent = item.message || importItemFallback(item.kind);
  li.appendChild(message);

  if (item.hint) {
    const hint = document.createElement("p");
    hint.className = "import-report__hint";
    hint.textContent = item.hint;
    li.appendChild(hint);
  }

  if (item.reason === "duplicate_in_library") {
    const actions = document.createElement("div");
    actions.className = "import-report__actions";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn btn-secondary btn-xs import-report__action";
    btn.textContent = "Открыть в библиотеке";
    btn.addEventListener("click", () => openLibraryForImportItem(item, box));
    actions.appendChild(btn);
    li.appendChild(actions);
  }

  const technical = item.details && item.details.detail ? String(item.details.detail) : "";
  if (technical) {
    const details = document.createElement("details");
    details.className = "import-report__tech";
    const toggle = document.createElement("summary");
    toggle.className = "import-report__tech-toggle";
    toggle.textContent = "Подробности";
    const text = document.createElement("div");
    text.className = "import-report__tech-text";
    text.textContent = technical;
    details.append(toggle, text);
    li.appendChild(details);
  }
  return li;
}

export function renderImportReport(result) {
  const summary = buildImportSummary(result);
  const issues = summary.issues;
  if (!issues.length) return null;
  const prev = document.getElementById("import-report");
  if (prev) prev.remove();

  const box = document.createElement("div");
  box.id = "import-report";
  box.className = "import-report";
  box.setAttribute("role", "status");

  const head = document.createElement("div");
  head.className = "import-report__head";
  const title = document.createElement("div");
  title.className = "import-report__title";
  title.textContent = "Отчёт об импорте";
  const close = document.createElement("button");
  close.type = "button";
  close.className = "import-report__close";
  close.innerHTML = icon("close", "sm");
  close.setAttribute("aria-label", "Закрыть отчёт");
  close.addEventListener("click", () => box.remove());
  head.append(title, close);

  const summaryEl = document.createElement("div");
  summaryEl.className = "import-report__summary";
  summaryEl.textContent = importSummaryLine(summary);
  box.append(head, summaryEl);

  for (const [key, label] of IMPORT_GROUPS) {
    const group = issues.filter((item) => importGroupKey(item) === key);
    if (!group.length) continue;
    const section = document.createElement("section");
    section.className = "import-report__group";
    section.dataset.kind = key;
    const caption = document.createElement("h3");
    caption.className = "import-report__group-label label-caps";
    caption.textContent = `${label} · ${formatNumberRu(group.length)}`;
    const list = document.createElement("ul");
    list.className = "import-report__list";
    for (const item of group) list.appendChild(buildImportReportItem(item, box));
    section.append(caption, list);
    box.appendChild(section);
  }

  const footer = document.querySelector("#sidebar .sidebar-footer");
  if (footer && footer.parentNode) {
    footer.parentNode.insertBefore(box, footer);
  } else {
    box.classList.add("is-floating");
    document.body.appendChild(box);
  }
  return box;
}

// Краткая сводка в тосте + подробный отчёт при наличии причин.
export function showImportReport(result) {
  const summary = buildImportSummary(result);
  if (summary.issues.length) renderImportReport(result);
  return summary;
}

function applyImportSuccess(res, added, summary) {
  state.libraryOpen = false;
  state.lastRunResult = null;
  state.workspaceForceReview = false;
  state.queue = res.queue || [];
  state.activeId = res.active_id;
  renderQueue();
  if (res.preview && res.preview.ok) {
    applyPreviewPayload(res.preview);
    syncResumePreviewDisplay(res.preview, res.preview.id || state.activeId);
  } else clearPreview(false);
  if (summary.issues.length) renderImportReport(res);
  showImportResultToast(res, added, summary, "ok");
}

export async function triggerPickFiles() {
  if (!api()) return;
  let res = null;
  try {
    res = await api().pick_files();
  } catch (_e) {
    showToast("Не удалось добавить книги", "warn");
    return;
  }
  if (!res) {
    showToast("Не удалось добавить книги", "warn");
    return;
  }
  if (res.cancelled) return;
  if (res.ok === false) {
    const issues = collectImportIssues(res);
    if (issues.length) renderImportReport(res);
    showToast(res.message || "Не удалось добавить книги", "warn");
    return;
  }
  const summary = buildImportSummary(res);
  const added = Number(res.added || 0) || 0;
  if (added > 0) {
    applyImportSuccess(res, added, summary);
  } else if (summary.issues.length) {
    renderImportReport(res);
    showImportResultToast(res, 0, summary, "warn");
  } else {
    showToast("Не удалось добавить книги", "warn");
  }
}

export async function triggerPickFolder() {
  if (!api()) return;
  let res = null;
  try {
    res = await api().pick_folder();
  } catch (_e) {
    showToast("Не удалось добавить книги из папки", "warn");
    return;
  }
  if (!res) {
    showToast("Не удалось добавить книги из папки", "warn");
    return;
  }
  if (res.cancelled) return;
  if (res.ok === false) {
    // Ошибка сервера: не очищаем текущую очередь и не показываем ложное «не найдено».
    const issues = collectImportIssues(res);
    if (issues.length) renderImportReport(res);
    showToast(res.message || "Не удалось прочитать папку", "warn");
    return;
  }
  const summary = buildImportSummary(res);
  const added = Number(res.added || 0) || 0;
  if (added > 0) {
    state.libraryOpen = false;
    state.lastRunResult = null;
    state.workspaceForceReview = false;
  }
  state.queue = res.queue || [];
  state.activeId = res.active_id;
  renderQueue();
  if (res.preview && res.preview.ok) {
    applyPreviewPayload(res.preview);
    syncResumePreviewDisplay(res.preview, res.preview.id || state.activeId);
  } else if (added > 0) clearPreview(false);
  if (added > 0) {
    if (summary.issues.length) renderImportReport(res);
    showImportResultToast(res, added, summary, "ok");
  } else if (summary.issues.length) {
    renderImportReport(res);
    showToast("Поддерживаемых книг не найдено", "info");
  } else {
    showToast("Поддерживаемых книг не найдено", "info");
  }
}

// Браузерный drag-and-drop: загружаем файлы через multipart-эндпоинт (как uploadViaInput).
async function uploadDroppedFiles(files) {
  if (!files || !files.length) return;
  const form = new FormData();
  for (const file of files) form.append("files", file);
  let data = null;
  try {
    const res = await fetch("/api/books/upload", { method: "POST", body: form });
    data = await res.json().catch(() => null);
    if (!data || typeof data !== "object" || Array.isArray(data)) data = {};
    if (!res.ok) {
      if (data.ok === undefined) data.ok = false;
      if (!data.message) {
        data.message = res.status >= 500
          ? "Приложение не смогло выполнить действие. Подробности записаны в журнал."
          : "Файлы не удалось загрузить. Попробуйте ещё раз.";
      }
    }
  } catch (_e) {
    showToast("Нет связи с приложением. Попробуйте ещё раз.", "warn");
    return;
  }
  if (Array.isArray(data.upload_issues) && !Array.isArray(data.issues)) {
    data.issues = data.upload_issues;
  }
  if (data.cancelled) return;
  if (data.ok === false) {
    const issues = collectImportIssues(data);
    if (issues.length) renderImportReport(data);
    showToast(data.message || "Не удалось добавить книги", "warn");
    return;
  }
  const summary = buildImportSummary(data);
  const added = Number(data.added || 0) || 0;
  if (added > 0) {
    applyImportSuccess(data, added, summary);
  } else if (summary.issues.length) {
    renderImportReport(data);
    showImportResultToast(data, 0, summary, "warn");
  } else {
    showToast("Не удалось добавить книги", "warn");
  }
}

export async function executeClearQueue() {
  if (!api()) return;
  const res = await api().clear_queue();
  if (res.ok) {
    state.queue = [];
    state.activeId = null;
    state.lastRunResult = null;
    state.workspaceForceReview = false;
    state.lastPct = 0;
    renderQueue();
    clearPreview();
    updateCounters({});
    syncIdleStepper();
    $("tel-title").textContent = "Книга готова к просмотру";
    $("tel-pct").textContent = "0%";
    $("tel-progress-bar").style.width = "0%";
  } else if (res.message) {
    showToast(res.message, "warn");
  }
}

// Инициализация событий DOM

export function bindEvents() {
  $("header-ai-pill").addEventListener("click", (e) => {
    e.stopPropagation();
    toggleModelSwitcher();
  });
  if ($("quick-provider-tabs")) {
    $("quick-provider-tabs").addEventListener("click", (e) => {
      e.stopPropagation();
      const btn = e.target.closest("[data-qm-provider]");
      if (!btn) return;
      state.quickProvider = btn.dataset.qmProvider || "local";
      state.quickModelQuery = "";
      renderModelSwitcher();
    });
  }
  if ($("quick-model-search")) {
    $("quick-model-search").addEventListener("input", (e) => {
      state.quickModelQuery = e.target.value || "";
      renderModelSwitcher();
    });
  }
  if ($("btn-quick-refresh-models")) {
    $("btn-quick-refresh-models").addEventListener("click", async () => {
      if (!api() || !api().fetch_provider_models) return;
      const pid = String(state.quickProvider || state.settings.active_provider || "local").toLowerCase();
      const btn = $("btn-quick-refresh-models");
      btn.disabled = true;
      btn.textContent = "…";
      try {
        const res = await api().fetch_provider_models(pid, "", "");
        if (res && res.ok) {
          if (res.settings) state.settings = res.settings;
          const activePid = String((state.settings && state.settings.active_provider) || "local").toLowerCase();
          if (pid === activePid) {
            state.models = res.models || state.models;
            if (Array.isArray(res.models_meta)) state.modelsMeta = res.models_meta;
          }
          renderModelSwitcher();
          showToast(`Список моделей обновлён (${(res.models || []).length})`, "ok");
        } else {
          showToast((res && res.message) || "Не удалось загрузить модели — проверьте ключ в настройках", "warn");
        }
      } finally {
        btn.disabled = false;
        btn.textContent = "Обновить";
      }
    });
  }
  if ($("quick-model-list")) {
    $("quick-model-list").addEventListener("click", async (e) => {
      const itemBtn = e.target.closest("[data-qm-model]");
      if (!itemBtn) return;
      const modelId = itemBtn.dataset.qmModel || "";
      const pid = String(state.quickProvider || state.settings.active_provider || "local").toLowerCase();
      if (!api() || !api().select_quick_model || !modelId) return;
      const res = await api().select_quick_model(pid, modelId);
      if (res && res.ok) {
        state.settings = res.settings || state.settings;
        state.connection = res.connection || state.connection;
        state.models = res.models || state.models;
        if (Array.isArray(res.models_meta)) state.modelsMeta = res.models_meta;
        if (res.active_pricing) state.activePricing = res.active_pricing;
        state.openrouterProvider = String((state.settings && state.settings.openrouter_provider) || "").trim().toLowerCase();
        state.openrouterProviderName = String((state.settings && state.settings.openrouter_provider_name) || "");
        state.openrouterAllowFallbacks = Boolean(state.settings && state.settings.openrouter_allow_fallbacks);
        if (pid === "openrouter" && modelId) loadOpenRouterEndpoints(modelId, false);
        toggleModelSwitcher(false);
        renderHeaderAiStatus();
        showToast(`Выбрана модель: ${formatShortModelName(modelId)}`, "ok");
      } else if (res && res.message) {
        showToast(res.message, "warn");
      }
    });
  }
  if ($("btn-quick-open-settings")) {
    $("btn-quick-open-settings").addEventListener("click", () => openSettingsModal("providers"));
  }
  if ($("model-switcher-popover")) {
    $("model-switcher-popover").addEventListener("click", (e) => {
      e.stopPropagation();
    });
    document.addEventListener("click", (e) => {
      if (!state.quickSwitcherOpen) return;
      const pop = $("model-switcher-popover");
      const pill = $("header-ai-pill");
      const path = typeof e.composedPath === "function" ? e.composedPath() : [];
      const inPop = Boolean(pop && (pop.contains(e.target) || path.includes(pop)));
      const inPill = Boolean(pill && (pill.contains(e.target) || path.includes(pill)));
      if (!inPop && !inPill) {
        toggleModelSwitcher(false);
      }
    });
  }
  if ($("btn-open-library")) {
    $("btn-open-library").addEventListener("click", () => {
      if (state.queue.length > 0 || state.activePreview || state.running) {
        state.libraryOpen = !state.libraryOpen;
        updateWorkspaceVisibility();
      } else {
        const shelf = $("library-shelf-section");
        if (shelf && !shelf.classList.contains("hidden")) {
          shelf.scrollIntoView({ behavior: "smooth", block: "start" });
        } else {
          triggerPickFiles();
        }
      }
    });
  }
  if ($("btn-return-processing")) {
    $("btn-return-processing").addEventListener("click", returnToProcessing);
  }
  if ($("btn-open-lib-root")) {
    $("btn-open-lib-root").addEventListener("click", async () => {
      if (api() && api().open_library_root) await api().open_library_root();
    });
  }
  if ($("btn-set-pick-lib")) $("btn-set-pick-lib").addEventListener("click", pickLibraryDir);
  if ($("btn-set-open-lib")) {
    $("btn-set-open-lib").addEventListener("click", async () => {
      if (api() && api().open_library_root) await api().open_library_root();
    });
  }
  if ($("lib-group-modes")) {
    $("lib-group-modes").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-lib-group]");
      if (!btn) return;
      state.libGrouping = btn.dataset.libGroup === "recent" ? "recent" : "author";
      renderLibraryShelf();
    });
  }
  if ($("lib-filters")) {
    $("lib-filters").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-lib-filter]");
      if (!btn) return;
      state.libFilter = btn.dataset.libFilter || "all";
      renderLibraryShelf();
    });
  }
  if ($("lib-search")) {
    $("lib-search").addEventListener("input", (e) => {
      state.libQuery = e.target.value || "";
      scheduleLibSearchRender();
    });
  }
  if ($("lib-grid")) {
    $("lib-grid").addEventListener("click", async (e) => {
      const toggleBtn = e.target.closest("[data-lib-toggle-author]");
      if (toggleBtn) {
        const author = toggleBtn.dataset.libToggleAuthor || "Без автора";
        if (state.collapsedLibAuthors.has(author)) state.collapsedLibAuthors.delete(author);
        else state.collapsedLibAuthors.add(author);
        renderLibraryShelf();
        return;
      }
      const actBtn = e.target.closest("[data-lib-action]");
      const card = e.target.closest(".lib-card[data-lib-id]");
      if (!actBtn || !card) return;
      const entryId = card.dataset.libId;
      const action = actBtn.dataset.libAction;
      if (action === "open") {
        await openLibraryBook(entryId);
      } else if (action === "resume") {
        if (state.running) {
          showToast("Сейчас уже идёт обработка — вернитесь к ней в шапке", "info");
          return;
        }
        const opened = await openLibraryBook(entryId);
        if (opened && opened.ok) {
          state.checkpointAction = "resume";
          await handleRunClick();
        }
      } else if (action === "return") {
        await returnToProcessing();
      } else if (action === "stats") {
        const entry = (state.library || []).find((x) => x.id === entryId);
        if (entry) openBookStatsModal(buildBookStatsFromLibraryEntry(entry));
      } else if (action === "folder") {
        if (api() && api().open_library_book_folder) {
          const res = await api().open_library_book_folder(entryId);
          if (res && !res.ok && res.message) showToast(res.message, "warn");
        }
      } else if (action === "file") {
        if (api() && api().open_library_book_file) {
          const res = await api().open_library_book_file(entryId);
          if (res && !res.ok && res.message) showToast(res.message, "warn");
        }
      } else if (action === "remove") {
        if (api() && api().remove_library_entry) {
          const res = await api().remove_library_entry(entryId);
          if (res && res.ok) {
            state.library = res.library || [];
            if (!state.library.length) state.libraryOpen = false;
            renderLibraryShelf();
            updateWorkspaceVisibility();
            showToast("Книга убрана с полки (файлы на диске сохранены)", "info");
          }
        }
      }
    });
  }
  $("btn-open-guide").addEventListener("click", () => openGuideModal("modes"));
  $("btn-open-settings").addEventListener("click", () => openSettingsModal("providers"));
  $("btn-alert-settings").addEventListener("click", () => openSettingsModal("providers"));
  $("btn-alert-close").addEventListener("click", hideAlert);

  $("btn-close-guide").addEventListener("click", closeGuideModal);
  $("btn-guide-ok").addEventListener("click", closeGuideModal);
  $("btn-guide-open-settings").addEventListener("click", () => {
    closeGuideModal();
    openSettingsModal("providers");
  });
  $("modal-guide").addEventListener("click", (e) => {
    if (e.target === $("modal-guide")) closeGuideModal();
  });
  document.querySelectorAll("#guide-tabs [data-guide-tab]").forEach((btn) => {
    btn.addEventListener("click", () => setGuideTab(btn.dataset.guideTab));
  });

  if ($("settings-tabs")) {
    $("settings-tabs").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-settings-tab]");
      if (btn) setSettingsTab(btn.dataset.settingsTab);
    });
  }
  if ($("provider-selector")) {
    $("provider-selector").addEventListener("click", (e) => {
      const card = e.target.closest("[data-provider-id]");
      if (card) selectSettingsProvider(card.dataset.providerId, true);
    });
  }
  if ($("set-model-trigger")) {
    $("set-model-trigger").addEventListener("click", (e) => {
      e.stopPropagation();
      toggleSettingsModelDropdown();
    });
  }
  if ($("set-model-dropdown")) {
    $("set-model-dropdown").addEventListener("click", (e) => e.stopPropagation());
  }
  if ($("set-model-list")) {
    $("set-model-list").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-set-model]");
      if (btn) selectSettingsModel(btn.dataset.setModel || "");
    });
  }
  if ($("set-model-search")) {
    $("set-model-search").addEventListener("input", (e) => {
      state.settingsModelQuery = e.target.value || "";
      renderSettingsModelOptions();
    });
  }
  if ($("set-or-provider")) {
    $("set-or-provider").addEventListener("change", (e) => {
      setOpenRouterProvider(e.target.value || "");
    });
  }
  if ($("set-or-allow-fallbacks")) {
    $("set-or-allow-fallbacks").addEventListener("change", (e) => {
      setOpenRouterAllowFallbacks(Boolean(e.target.checked));
    });
  }
  if ($("btn-refresh-or-providers")) {
    $("btn-refresh-or-providers").addEventListener("click", () => {
      refreshOpenRouterProviders();
    });
  }
  const setContentEl = document.querySelector("#modal-settings .settings-content");
  if (setContentEl) {
    setContentEl.addEventListener("scroll", () => {
      if (state.settingsModelDropdownOpen) toggleSettingsModelDropdown(false);
    });
  }
  document.addEventListener("click", (e) => {
    if (!state.settingsModelDropdownOpen) return;
    const combo = $("set-model-combo");
    const path = typeof e.composedPath === "function" ? e.composedPath() : [];
    if (combo && !combo.contains(e.target) && !path.includes(combo)) {
      toggleSettingsModelDropdown(false);
    }
  });
  if ($("btn-dict-add")) {
    $("btn-dict-add").addEventListener("click", () => {
      if ($("set-dict-add-input")) addCustomDictTerms($("set-dict-add-input").value);
    });
  }
  if ($("set-dict-add-input")) {
    $("set-dict-add-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        addCustomDictTerms($("set-dict-add-input").value);
      }
    });
  }
  if ($("set-custom-dict-tags")) {
    $("set-custom-dict-tags").addEventListener("click", (e) => {
      const rm = e.target.closest("[data-dict-rm]");
      if (!rm) return;
      const idx = Number(rm.dataset.dictRm);
      if (Number.isInteger(idx) && idx >= 0 && idx < state.settingsCustomDictTerms.length) {
        state.settingsCustomDictTerms.splice(idx, 1);
        renderCustomDictTags();
      }
    });
  }
  if ($("btn-dict-custom-clear")) {
    $("btn-dict-custom-clear").addEventListener("click", () => {
      state.settingsCustomDictTerms = [];
      renderCustomDictTags();
    });
  }
  if ($("set-dict-auto-search")) {
    $("set-dict-auto-search").addEventListener("input", (e) => {
      state.settingsDictAutoQuery = e.target.value || "";
      renderAutoDictPills();
    });
  }
  if ($("set-dict-auto")) {
    $("set-dict-auto").addEventListener("click", (e) => {
      const rm = e.target.closest("[data-auto-rm]");
      if (!rm) return;
      excludeAutoDictTerm(rm.dataset.autoRm);
    });
  }
  if ($("btn-dict-auto-reset")) {
    $("btn-dict-auto-reset").addEventListener("click", () => {
      state.settingsDictAutoQuery = "";
      if ($("set-dict-auto-search")) $("set-dict-auto-search").value = "";
      renderAutoDictPills();
    });
  }
  $("btn-close-settings").addEventListener("click", closeSettingsModal);
  $("btn-cancel-settings").addEventListener("click", closeSettingsModal);
  $("btn-save-settings").addEventListener("click", saveSettingsFromModal);
  $("btn-test-conn").addEventListener("click", testSettingsConnection);
  $("btn-refresh-models").addEventListener("click", testSettingsConnection);

  $("btn-toggle-key").addEventListener("click", () => {
    state.keyVisible = !state.keyVisible;
    $("set-key").type = state.keyVisible ? "text" : "password";
    $("btn-toggle-key").textContent = state.keyVisible ? "Скрыть" : "Показать";
  });
  $("btn-paste-key").addEventListener("click", async () => {
    if (!api()) return;
    const res = await api().read_clipboard_text();
    if (res && res.ok && res.text) {
      $("set-key").value = res.text.replace(/[\r\n]/g, "").trim();
      showToast("Ключ вставлен из буфера обмена", "ok");
    } else {
      showToast("Буфер обмена пуст", "warn");
    }
  });

  $("btn-toggle-custom-tasks").addEventListener("click", () => {
    const box = $("sidebar-custom-tasks");
    const open = box.classList.toggle("hidden") === false;
    $("btn-toggle-custom-tasks").setAttribute("aria-expanded", String(open));
  });

  ["chk-encoding", "chk-structure", "chk-typography", "chk-ai-meta", "chk-ai-headings", "chk-ai-ocr", "chk-ai-proofread"].forEach((id) => {
    $(id).addEventListener("change", () => {
      applyPreset("custom", false);
      syncTaskControlsUI();
      syncIdleStepper();
      refreshCostEstimate();
    });
  });

  document.querySelectorAll("#proofread-mode-row [data-pr-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      setProofreadMode(btn.dataset.prMode, true);
      refreshCostEstimate();
    });
  });

  $("btn-key-help").addEventListener("click", (e) => {
    e.stopPropagation();
    toggleKeyHelp();
  });
  document.addEventListener("click", (e) => {
    const pop = $("key-help-pop");
    if (pop && !pop.classList.contains("hidden") && !pop.contains(e.target) && e.target !== $("btn-key-help")) {
      toggleKeyHelp(false);
    }
  });
  $("btn-open-logs").addEventListener("click", async () => {
    if (!api()) return;
    const res = await api().open_logs_folder();
    if (!res || !res.ok) showToast((res && res.message) || "Не удалось открыть папку с логами", "warn");
  });
  $("btn-copy-sysinfo").addEventListener("click", async () => {
    if (!api()) return;
    const res = await api().get_system_info();
    if (res && res.ok) copyPlainText(res.text);
  });

  $("btn-add-files").addEventListener("click", triggerPickFiles);
  $("btn-add-folder").addEventListener("click", triggerPickFolder);
  $("btn-hero-files").addEventListener("click", triggerPickFiles);
  $("btn-hero-folder").addEventListener("click", triggerPickFolder);

  document.querySelectorAll("[data-preset]").forEach((btn) => {
    btn.addEventListener("click", () => applyPreset(btn.dataset.preset, true));
  });
  document.querySelectorAll("#proc-view-switch [data-proc-view]").forEach((btn) => {
    btn.addEventListener("click", () => setProcView(btn.dataset.procView));
  });
  $("btn-proc-details").addEventListener("click", () => {
    state.procDetailsOpen = !state.procDetailsOpen;
    $("btn-proc-details").setAttribute("aria-expanded", String(state.procDetailsOpen));
    $("proc-stepper-collapse").classList.toggle("hidden", !state.procDetailsOpen);
  });
  $("proc-last-edit").addEventListener("click", () => setProcView("live"));
  $("btn-tel-stages").addEventListener("click", () => {
    state.telStagesOpen = !state.telStagesOpen;
    $("btn-tel-stages").setAttribute("aria-expanded", String(state.telStagesOpen));
    $("tel-stepper-collapse").classList.toggle("hidden", !state.telStagesOpen);
  });
  $("btn-tel-save").addEventListener("click", () => $("btn-save-book").click());

  if ($("res-tiles")) {
    $("res-tiles").addEventListener("click", (e) => {
      const btn = e.target.closest('[data-res-action="review"]');
      if (!btn) return;
      state.workspaceForceReview = true;
      state.editFilter = "review";
      state.editsVisibleLimit = 50;
      document.querySelectorAll("#edit-filters .filter-pill").forEach((p) => {
        p.classList.toggle("is-active", p.dataset.kind === "review");
      });
      updateWorkspaceVisibility();
      switchTab("edits");
      renderEditsFeed();
    });
  }
  $("btn-res-review").addEventListener("click", () => {
    state.workspaceForceReview = true;
    updateWorkspaceVisibility();
    switchTab("edits");
  });
  $("btn-res-logs").addEventListener("click", async () => {
    if (!api()) return;
    const res = await api().open_logs_folder();
    if (!res || !res.ok) showToast((res && res.message) || "Не удалось открыть папку с журналом", "warn");
  });
  $("btn-res-folder").addEventListener("click", async () => {
    const id = state.activeId || (state.queue[0] && state.queue[0].id);
    if (api() && id) await api().open_item_folder(id);
  });
  $("btn-res-open-book").addEventListener("click", async () => {
    const id = state.activeId || (state.queue[0] && state.queue[0].id);
    if (api() && id && api().open_item_file) {
      const res = await api().open_item_file(id);
      if (res && !res.ok && res.message) {
        showToast(res.message, "warn");
      }
    }
  });

  const closeConfirmClear = () => $("modal-confirm-clear").classList.add("hidden");
  $("btn-close-confirm-clear").addEventListener("click", closeConfirmClear);
  $("btn-confirm-clear-cancel").addEventListener("click", closeConfirmClear);
  $("btn-confirm-clear-ok").addEventListener("click", async () => {
    closeConfirmClear();
    await executeClearQueue();
  });
  $("btn-clear-queue").addEventListener("click", async () => {
    if (!api() || state.running || !state.queue.length) return;
    if (state.queue.length >= 3) {
      $("confirm-clear-msg").textContent = `Очистить очередь из ${state.queue.length} книг? Несохранённые правки в предпросмотре будут сброшены.`;
      $("modal-confirm-clear").classList.remove("hidden");
      return;
    }
    await executeClearQueue();
  });

  document.querySelectorAll("[data-save-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      setSaveMode(btn.dataset.saveMode, true);
    });
  });

  $("btn-run").addEventListener("click", handleRunClick);
  $("btn-stop").addEventListener("click", async () => {
    if (api()) await api().stop_processing();
  });

  // Pre-flight modal
  setConnectionListener((lost) => {
    const banner = $("conn-banner");
    if (banner) banner.classList.toggle("hidden", !lost);
    document.body.classList.toggle("has-conn-banner", lost);
    if (!lost) {
      showToast("Связь восстановлена", "ok");
      retryFailedPreview();
    }
  });
  $("btn-conn-retry").addEventListener("click", async () => {
    const a = api();
    if (a && a.get_initial_state) await a.get_initial_state();
  });
  const closePf = () => $("modal-preflight").classList.add("hidden");
  $("btn-close-preflight").addEventListener("click", closePf);
  $("btn-pf-cancel").addEventListener("click", closePf);
  $("btn-pf-settings").addEventListener("click", () => {
    closePf();
    openSettingsModal();
  });
  $("btn-pf-lxml").addEventListener("click", async () => {
    closePf();
    if (api()) {
      state.libraryOpen = false;
      await api().start_processing(currentRunOptions(), true);
      state.checkpointAction = "resume";
    }
  });

  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.code === "KeyF") {
      const activeVisible = !$("workspace-active").classList.contains("hidden");
      const modalOpen = !$("modal-settings").classList.contains("hidden")
        || !$("modal-guide").classList.contains("hidden")
        || !$("modal-preflight").classList.contains("hidden")
        || !$("modal-confirm-clear").classList.contains("hidden");
      if (activeVisible && !modalOpen && state.activeTab === "edits") {
        e.preventDefault();
        const inp = $("edit-search");
        inp.focus();
        inp.select();
      }
      return;
    }
    if (e.key === "Escape") {
      if (document.activeElement === $("edit-search") && $("edit-search").value) {
        $("edit-search").value = "";
        state.editQuery = "";
        state.editsVisibleLimit = 50;
        updateSearchUI();
        scheduleEditSearchRender.cancel();
        renderEditsFeed();
        return;
      }
      if (state.quickSwitcherOpen) {
        toggleModelSwitcher(false);
        return;
      }
      if (state.settingsModelDropdownOpen) {
        toggleSettingsModelDropdown(false);
        return;
      }
      closeSettingsModal();
      closeGuideModal();
      closeBookStatsModal();
      closePf();
      closeConfirmClear();
    }
  });

  // Навигация «Список / В тексте», статистика и меню инструментов
  if ($("btn-book-stats")) {
    $("btn-book-stats").addEventListener("click", () => openBookStatsModal());
  }
  if ($("btn-close-book-stats")) $("btn-close-book-stats").addEventListener("click", closeBookStatsModal);
  if ($("btn-book-stats-ok")) $("btn-book-stats-ok").addEventListener("click", closeBookStatsModal);
  if ($("btn-copy-book-stats")) $("btn-copy-book-stats").addEventListener("click", copyBookStatsReport);
  if ($("modal-book-stats")) {
    $("modal-book-stats").addEventListener("click", (e) => {
      if (e.target === $("modal-book-stats")) closeBookStatsModal();
    });
  }
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });
  const moreBtn = $("btn-more-menu");
  const morePop = $("more-menu-popover");
  const closeMoreMenu = () => {
    morePop.classList.add("hidden");
    moreBtn.setAttribute("aria-expanded", "false");
  };
  moreBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    const willOpen = morePop.classList.contains("hidden");
    morePop.classList.toggle("hidden", !willOpen);
    moreBtn.setAttribute("aria-expanded", String(willOpen));
  });
  document.querySelectorAll("#more-menu-popover [data-tab-menu]").forEach((btn) => {
    btn.addEventListener("click", () => {
      closeMoreMenu();
      switchTab(btn.dataset.tabMenu);
    });
  });
  document.querySelectorAll('#more-menu-popover [data-action="book-stats"]').forEach((btn) => {
    btn.addEventListener("click", () => {
      closeMoreMenu();
      openBookStatsModal();
    });
  });
  document.addEventListener("click", (e) => {
    if (!morePop.classList.contains("hidden") && !morePop.contains(e.target) && e.target !== moreBtn) {
      closeMoreMenu();
    }
  });
  $("btn-back-to-review").addEventListener("click", () => switchTab("edits"));
  $("btn-toggle-meta").addEventListener("click", () => {
    const col = $("meta-bar-collapse");
    const open = col.classList.toggle("hidden") === false;
    $("btn-toggle-meta").setAttribute("aria-expanded", String(open));
  });
  $("btn-accept-confident").addEventListener("click", handleAcceptConfident);
  $("btn-accept-all").addEventListener("click", handleAcceptAll);
  initUpdateUi();
  document.querySelectorAll("#edits-grouping-modes .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.editsGrouping = btn.dataset.grouping === "chapter" ? "chapter" : "type";
      document.querySelectorAll("#edits-grouping-modes .seg-btn").forEach((b) => {
        b.classList.toggle("is-active", b === btn);
      });
      renderEditsFeed();
    });
  });

  // Фильтры правок Было -> Стало, поиск и группировка
  document.querySelectorAll("#edit-filters .filter-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      state.editFilter = pill.dataset.kind;
      state.editsVisibleLimit = 50;
      document.querySelectorAll("#edit-filters .filter-pill").forEach((p) => {
        p.classList.toggle("is-active", p === pill);
      });
      renderEditsFeed();
    });
  });
  $("edit-search").addEventListener("input", (e) => {
    state.editQuery = e.target.value || "";
    state.editsVisibleLimit = 50;
    updateSearchUI();
    scheduleEditSearchRender();
  });
  $("btn-clear-search").addEventListener("click", () => {
    $("edit-search").value = "";
    state.editQuery = "";
    state.editsVisibleLimit = 50;
    updateSearchUI();
    scheduleEditSearchRender.cancel();
    renderEditsFeed();
    $("edit-search").focus();
  });
  $("btn-expand-all").addEventListener("click", () => {
    state.collapsedChapters.clear();
    state.collapsedTypeGroups.clear();
    $("edits-feed").querySelectorAll(".chapter-group.is-collapsed, .type-group.is-collapsed").forEach((g) => g.classList.remove("is-collapsed"));
    $("edits-feed").querySelectorAll(".chapter-toggle, .type-toggle").forEach((b) => b.setAttribute("aria-expanded", "true"));
  });
  $("btn-collapse-all").addEventListener("click", () => {
    $("edits-feed").querySelectorAll(".chapter-toggle").forEach((b) => {
      if (b.dataset.chapter) {
        state.collapsedChapters.add(b.dataset.chapter);
        const g = b.closest(".chapter-group");
        if (g) g.classList.add("is-collapsed");
      } else if (b.dataset.gkey) {
        state.collapsedTypeGroups.add(b.dataset.gkey);
        const g = b.closest(".type-group");
        if (g) g.classList.add("is-collapsed");
      }
      b.setAttribute("aria-expanded", "false");
    });
  });

  // Журнал: фильтрация по уровням и копирование
  $("log-filters").querySelectorAll(".filter-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      state.logFilter = pill.dataset.lvl || "all";
      $("log-filters").querySelectorAll(".filter-pill").forEach((p) => {
        p.classList.toggle("is-active", p === pill);
      });
      renderLogs();
    });
  });
  $("btn-copy-log").addEventListener("click", async () => {
    const f = state.logFilter || "all";
    const entries = getNormalizedLogEntries().filter((e) => f === "all" || e.lvl === f);
    const text = entries.map((e) => e.detail ? `${e.tag}: ${e.text}\n  [Подробности] ${e.detail}` : `${e.tag}: ${e.text}`).join("\n");
    if (!text) {
      showToast("Журнал пуст — нечего копировать", "info");
      return;
    }
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        throw new Error("no clipboard");
      }
      showToast("Отчёт скопирован в буфер обмена", "ok");
    } catch (_e) {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try {
        document.execCommand("copy");
        showToast("Отчёт скопирован в буфер обмена", "ok");
      } catch (_e2) {
        showToast("Не удалось скопировать журнал", "warn");
      }
      ta.remove();
    }
  });

  // Метаданные
  $("btn-apply-meta").addEventListener("click", async () => {
    if (!api() || !state.activeId) return;
    const res = await api().apply_metadata(
      state.activeId,
      $("meta-title").value,
      $("meta-first").value,
      $("meta-last").value
    );
    if (res && res.ok) {
      applyPreviewPayload(res);
      refreshLibraryQuiet();
      showToast("Метаданные применены в книгу", "ok");
    }
  });

  const saveCurrent = async () => {
    if (!api() || !state.activeId) return;
    const idNow = state.activeId;
    if (state.xmlDebounce) {
      clearTimeout(state.xmlDebounce);
      state.xmlDebounce = null;
    }
    // Ручную правку XML сначала отправляем в backend; дальше всегда сохраняем
    // актуальный XML книги (null), а не лениво пустой редактор скрытой вкладки.
    const xmlEd = $("xml-editor");
    if (state.xmlUserEdited && xmlEd && xmlEd.value.trim()) {
      const live = await api().live_edit_xml(idNow, xmlEd.value);
      if (live && live.ok) {
        state.xmlUserEdited = false;
        applyPreviewPayload(live);
      } else if (live) {
        showToast(live.message || "Не удалось применить XML перед сохранением", "warn");
        return;
      }
    }
    const res = await api().save_item_edits(idNow, null, state.saveMode);
    if (res && res.ok) {
      if (res.preview) applyPreviewPayload(res.preview);
      if (Array.isArray(res.library)) {
        state.library = res.library;
        renderLibraryShelf();
      } else {
        refreshLibraryQuiet();
      }
      showToast(res.message || "Сохранено", "ok", {
        label: "Открыть папку",
        onClick: () => api() && api().open_item_folder(idNow),
      });
    } else {
      showToast((res && res.message) || "Не удалось сохранить", "warn");
    }
  };
  $("btn-save-book").addEventListener("click", saveCurrent);
  if ($("btn-save-now")) $("btn-save-now").addEventListener("click", saveCurrent);
  $("btn-xml-save").addEventListener("click", saveCurrent);
  $("btn-open-folder").addEventListener("click", async () => {
    if (api() && state.activeId) await api().open_item_folder(state.activeId);
  });
  $("btn-xml-revert").addEventListener("click", async () => {
    if (!api() || !state.activeId) return;
    const res = await api().revert_item_edits(state.activeId);
    if (res && res.ok) {
      applyPreviewPayload(res);
      showToast("Изменения XML сброшены", "info");
    }
  });

  // Управление режимом «Книга (До / После)» и живое редактирование абзацев
  document.querySelectorAll("#book-view-modes .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => setBookMode(btn.dataset.bookMode));
  });
  document.querySelectorAll("#book-scope-modes .seg-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const sc = btn.dataset.bookScope;
      if (sc === "all" && state.activePreview && state.activePreview.compare_is_light && !state.running && api() && state.activeId) {
        const full = await api().select_item(state.activeId);
        if (full && full.ok) {
          applyPreviewPayload(full);
          syncResumePreviewDisplay(full, state.activeId);
        }
      }
      setBookScope(sc);
    });
  });
  $("btn-prev-change").addEventListener("click", () => navigateChange(-1));
  $("btn-next-change").addEventListener("click", () => navigateChange(1));

  const bindInlineEdit = (containerEl) => {
    containerEl.addEventListener("click", async (e) => {
      const gap = e.target.closest(".cmp-gap");
      if (gap) {
        if (state.running) {
          showToast("Полный текст книги откроется сразу после окончания этапа", "info");
          return;
        }
        if (state.activePreview && state.activePreview.compare_is_light && api() && state.activeId) {
          const full = await api().select_item(state.activeId);
          if (full && full.ok) {
            applyPreviewPayload(full);
            syncResumePreviewDisplay(full, state.activeId);
          }
        }
        setBookScope("all");
      }
    });
    containerEl.addEventListener("focusin", (e) => {
      const target = e.target.closest("[data-p-idx]");
      if (target) {
        target.dataset.origEditText = (target.innerText || "").replace(/\s+/g, " ").trim();
      }
    });
    containerEl.addEventListener("keydown", (e) => {
      const target = e.target.closest("[data-p-idx]");
      if (!target) return;
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        target.blur();
      } else if (e.key === "Escape") {
        e.preventDefault();
        if (typeof target.dataset.origEditText === "string") {
          target.textContent = target.dataset.origEditText;
        }
        target.blur();
      }
    });
    containerEl.addEventListener("focusout", async (e) => {
      const target = e.target.closest("[data-p-idx]");
      if (!target || state.running || !api() || !state.activeId) return;
      const pIdx = Number(target.dataset.pIdx);
      const orig = target.dataset.origEditText ?? "";
      const nextTxt = (target.innerText || "").replace(/\s+/g, " ").trim();
      if (!nextTxt || nextTxt === orig) return;
      const res = await api().edit_paragraph(state.activeId, pIdx, nextTxt);
      if (res && res.ok && !res.unchanged) {
        applyPreviewPayload(res);
        refreshLibraryQuiet();
        showToast("Правка абзаца применена в книгу", "ok");
      } else if (res && !res.ok && res.message) {
        showToast(res.message, "warn");
      }
    });
  };
  bindInlineEdit($("book-compare-grid"));
  bindInlineEdit($("book-reader-content"));

  // XML редактор и скролл-синхронизация (включая линейку номеров строк)
  const xmlEd = $("xml-editor");
  xmlEd.addEventListener("scroll", () => {
    $("xml-highlight").scrollTop = xmlEd.scrollTop;
    $("xml-highlight").scrollLeft = xmlEd.scrollLeft;
    $("xml-gutter").scrollTop = xmlEd.scrollTop;
  });
  if (typeof ResizeObserver !== "undefined" && xmlEd.parentElement) {
    const ro = new ResizeObserver(() => {
      if (state.activeTab === "xml") syncXmlGutter();
    });
    ro.observe(xmlEd.parentElement);
  }
  window.addEventListener("resize", () => {
    updateTabIndicator();
    if (state.activeTab === "xml") syncXmlGutter();
  });
  xmlEd.addEventListener("input", () => {
    state.xmlUserEdited = true;
    syncXmlHighlight();
    if (state.xmlDebounce) clearTimeout(state.xmlDebounce);
    state.xmlDebounce = setTimeout(async () => {
      if (!api() || !state.activeId) return;
      if (!xmlEd.value.trim()) return;
      const res = await api().live_edit_xml(state.activeId, xmlEd.value);
      if (res && res.ok) {
        state.xmlUserEdited = false;
        applyPreviewPayload(res);
      }
    }, 180);
  });

  document.querySelectorAll("#xml-view-modes .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => setXmlMode(btn.dataset.xmlMode));
  });
  $("chk-diff-wrap").addEventListener("change", () => {
    const wrapOn = $("chk-diff-wrap").checked;
    $("xml-editor-wrap").classList.toggle("is-wrap", wrapOn);
    $("xml-editor").wrap = wrapOn ? "soft" : "off";
    syncXmlHighlight();
    if (state.activePreview) {
      renderDiffLines(
        state.activePreview.diff_lines || [],
        state.activePreview.diff_added || 0,
        state.activePreview.diff_removed || 0
      );
    }
  });

  // Визуальная подсветка Drag & Drop по всему окну (без мерцания на дочерних узлах)
  let dragDepth = 0;
  const setDragActive = (active) => {
    document.body.classList.toggle("is-dragover", active);
    $("sidebar").classList.toggle("is-dragover", active);
    $("hero-dropzone").classList.toggle("is-dragover", active);
    $("hero-drop-title").textContent = active ? "Отпустите, чтобы добавить" : "Перетащите книги сюда";
    const hasBooks = state.queue.length > 0 || Boolean(state.activePreview);
    $("drag-overlay").classList.toggle("hidden", !(active && hasBooks));
  };
  document.addEventListener("dragenter", (e) => {
    e.preventDefault();
    dragDepth += 1;
    setDragActive(true);
  });
  document.addEventListener("dragover", (e) => {
    e.preventDefault();
    if (!document.body.classList.contains("is-dragover")) setDragActive(true);
  });
  document.addEventListener("dragleave", (e) => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0 || (e.clientX <= 0 && e.clientY <= 0)) {
      dragDepth = 0;
      setDragActive(false);
    }
  });
  document.addEventListener("drop", (e) => {
    e.preventDefault();
    dragDepth = 0;
    setDragActive(false);
    // В desktop-режиме пути приходят через launcher (событие queue_dropped).
    if (nativeApi()) return;
    const files = e.dataTransfer && e.dataTransfer.files
      ? Array.from(e.dataTransfer.files)
      : [];
    if (!files.length) return;
    uploadDroppedFiles(files);
  });

  initSplitter();
}

export let uiInitialized = false;

export function initUiOnce() {
  if (uiInitialized) return;
  uiInitialized = true;
  bindEvents();
  updateSearchUI();
  updateEditFilterCounts([]);
  renderLogs();
  setXmlMode("split");
  setBookMode("compare");
  setBookScope("all");
  setProofreadMode(state.settings.proofread_mode || "smart", false);
  setSaveMode(state.settings.save_mode || state.saveMode || "library", false);
  updateLibraryDirLabels();
  renderLibraryShelf();
  syncTaskControlsUI();
  syncIdleStepper();
  updateWorkspaceVisibility();
  requestAnimationFrame(updateTabIndicator);
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(() => {
      updateTabIndicator();
      if (state.activeTab === "xml") syncXmlGutter();
    });
  }
}

export let backendConnected = false;

export async function bootstrap() {
  initUiOnce();
  if (backendConnected || !api()) return;
  backendConnected = true;

  const init = await api().get_initial_state();
  state.settings = init.settings || state.settings;
  state.presets = init.presets || [];
  state.providerDefs = init.provider_defs || state.providerDefs || [];
  state.models = init.models || [];
  state.modelsMeta = init.models_meta || [];
  state.activePricing = init.active_pricing || null;
  state.connection = init.connection || state.connection;
  state.quickProvider = String((state.settings && state.settings.active_provider) || "local").toLowerCase();
  state.editingProvider = state.quickProvider;
  state.openrouterProvider = String((state.settings && state.settings.openrouter_provider) || "").trim().toLowerCase();
  state.openrouterProviderName = String((state.settings && state.settings.openrouter_provider_name) || "");
  state.openrouterAllowFallbacks = Boolean(state.settings && state.settings.openrouter_allow_fallbacks);
  state.queue = init.queue || [];
  state.library = Array.isArray(init.library) ? init.library : [];
  state.activeId = init.active_id || null;

  setSaveMode(state.settings.save_mode || "library", false);
  updateLibraryDirLabels();
  renderLibraryShelf();
  setProofreadMode(state.settings.proofread_mode || "smart", false);
  if (!state.settings.use_ai) {
    applyPreset("typo", false);
  } else if (state.settings.proofread_mode === "full") {
    applyPreset("full", false);
  } else {
    applyPreset("fast", false);
  }
  renderHeaderAiStatus();
  renderModelSwitcher();
  renderQueue();
  syncIdleStepper();
  const resumeItemLoose = (x) => Boolean(x && (
    x.resumed === true
    || (Array.isArray(x.completed_stages) && x.completed_stages.length > 0)
    || Number(x.resume_pct || 0) > 0
    || (x.has_checkpoint && Number(x.checkpoint_pct || 0) > 0)
  ));
  const resumeQueueItem = state.queue.find((x) => x && x.id === state.activeId && resumeItemLoose(x))
    || state.queue.find(resumeItemLoose);
  if (resumeQueueItem) {
    applyCompletedStages(resumeQueueItem.completed_stages || []);
    restoreResumePayload({
      item_id: resumeQueueItem.id,
      resumed: true,
      completed_stages: resumeQueueItem.completed_stages || [],
      resume_pct: resumeQueueItem.resume_pct != null
        ? resumeQueueItem.resume_pct
        : (resumeQueueItem.checkpoint_pct != null ? resumeQueueItem.checkpoint_pct : 0),
      current_batch: resumeQueueItem.current_batch,
      total_batches: Number(resumeQueueItem.checkpoint_total || 0) > 0
        ? resumeQueueItem.checkpoint_total
        : undefined,
      completed_batches: resumeQueueItem.checkpoint_completed,
      usage: resumeQueueItem.ai_usage || undefined,
    }, {
      itemId: resumeQueueItem.id,
      skipStages: true,
      skipEdits: true,
      resetPhrase: true,
    });
    updateRunButtonLabel();
  }
  // Активная книга после перезагрузки окна: подгружаем превью, чтобы лента правок
  // и «Список N» не оставались пустыми до первого клика по карточке.
  if (state.activeId && api() && api().select_item) {
    const bootId = state.activeId;
    try {
      const payload = await api().select_item(bootId);
      if (state.activeId === bootId && payload && payload.ok) applyPreviewPayload(payload);
    } catch (_e) {
      // Книга останется без превью — как и раньше, пока её не выберут вручную.
    }
  }
  setPollRate(750);

  // Автопроверка подключения при старте (если включена и есть URL)
  if (state.settings.auto_connect && state.settings.use_ai) {
    const activePid = String((state.settings && state.settings.active_provider) || "local").toLowerCase();
    const res = await api().test_connection("", "", 6.0, activePid);
    state.connection = res;
    if (res.ok) {
      state.models = res.models || [];
      if (Array.isArray(res.models_meta)) state.modelsMeta = res.models_meta;
      if (res.active_pricing) state.activePricing = res.active_pricing;
      if (res.settings) state.settings = res.settings;
    }
    renderHeaderAiStatus();
    renderModelSwitcher();
  }
}

if (document.readyState === "loading") {
  window.addEventListener("DOMContentLoaded", initUiOnce);
} else {
  initUiOnce();
}
window.addEventListener("pywebviewready", bootstrap);
if (window.pywebview && window.pywebview.api) {
  bootstrap();
} else if (window.location.protocol === "http:" || window.location.protocol === "https:") {
  bootstrap();
}

// Экспорт хука для автономной визуальной проверки вёрстки

window.__FB2_STUDIO_TEST__ = {
  applyPreviewPayload,
  clearPreview,
  renderQueue,
  renderLibraryShelf,
  setSaveMode,
  updateLibraryDirLabels,
  openLibraryBook,
  renderHeaderAiStatus,
  renderCoverTileHtml,
  renderProcLivePreview,
  renderResultScreen,
  applyPreset,
  setProcView,
  renderEditsFeed,
  renderLogs,
  updateTabIndicator,
  updateEditFilterCounts,
  syncXmlHighlight,
  syncXmlGutter,
  showToast,
  switchTab,
  setXmlMode,
  setBookMode,
  setBookScope,
  navigateChange,
  setStageState,
  resetStepper,
  syncIdleStepper,
  setProofreadMode,
  updateWorkspaceVisibility,
  syncActiveBookHeader,
  setRunningUI,
  updateCounters,
  openSettingsModal,
  setSettingsTab,
  selectSettingsProvider,
  toggleModelSwitcher,
  renderModelSwitcher,
  renderProcTelemetry,
  formatUsageDetailedRu,
  openGuideModal,
  closeGuideModal,
  setGuideTab,
  openBookStatsModal,
  closeBookStatsModal,
  getActiveBookStats,
  pollEvents,
  pluralRu,
  formatShortModelName,
  formatFileSize,
  formatEtaRu,
  tickRunClock,
  state,
};
