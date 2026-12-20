/* Модуль main.js — выделен из прежнего app.js без изменения поведения (no build step). */
"use strict";

import { $, state } from "./state.js";
import { aiBannerParts, aiOutcomeTitle, itemAiOutcome, retryAi } from "./aioutcome.js";
import { startRunWithSources } from "./settings.js";
import { confirmWorkLink, groupLibraryEntries, workCards, workFilesHtml, workLabels } from "./libraryworks.js";
import { computeBookInitials, coverTone, typoCoverInner, escapeHtml, formatCostUsdShort, formatEtaRu, formatFileSize, formatLibDate, formatShortModelName, formatUsageDetailedRu, isPlaceholderAuthor, libraryFilters, normalizeAuthorDisplay, normalizeDateMs, pluralRu } from "./utils.js";
import { applyDomTranslations, getLang, initLangFromStorage, setLang, t, tp } from "./i18n.js";
import { bindLibraryTrash } from "./libraryTrash.js";
import { api, isConnectionLost, nativeApi, setConnectionListener } from "./api.js";
import { TERMS, formatNumberRu } from "./messages.js";
import { icon, progressRing, setRingProgress } from "./icons.js";
import { renderRunPill, toggleRunPopover } from "./runpopover.js";
import { fixedMarkHtml, statusLabelHtml } from "./status.js";
import "./modal_dismiss.js";
import { applyCompletedStages, applyDoneBookStepper, pollEvents, renderCoverTileHtml, renderProcLivePreview, renderProcTelemetry, renderResultScreen, resetStepper, restoreResumePayload, setPollRate, setProcView, setRunningUI, setStageState, syncIdleStepper, syncResumePreviewDisplay, tickRunClock, updateCounters } from "./progress.js";
import { askPendingBeforeSave, passportChipText } from "./review.js";
import { appendQueueItems, applyPreviewPayload, clearPreview, getNormalizedLogEntries, handleAcceptAll, handleAcceptConfident, initSplitter, isActiveBookProcessing, navigateChange, patchQueueItemMeta, renderDiffLines, renderEditsFeed, renderLogs, renderQueue, retryFailedPreview, setBookMode, setBookScope, setXmlMode, switchTab, syncXmlGutter, syncXmlHighlight, toggleQueueSort, updateEditFilterCounts, updateSearchUI, updateTabIndicator } from "./review.js";
import { addCustomDictTerms, autoConnectOnStartup, resetSettingsConnection, buildBookStatsFromLibraryEntry, closeBookStatsModal, closeGuideModal, closeSettingsModal, copyBookStatsReport, copyPlainText, excludeAutoDictTerm, getActiveBookStats, handleRunClick, loadOpenRouterEndpoints, openBookStatsModal, openGuideModal, openSettingsModal, refreshCostEstimate, refreshOpenRouterProviders, renderAutoDictPills, renderCustomDictTags, renderHeaderAiStatus, renderModelSwitcher, renderSettingsModelOptions, rerenderSettingsIfOpen, sanitizeParallelBooks, saveSettingsFromModal, selectSettingsModel, selectSettingsProvider, setGuideTab, setOpenRouterAllowFallbacks, setOpenRouterProvider, setSettingsTab, syncParallelBooksUI, syncUiLangControl, testSettingsConnection, toggleKeyHelp, toggleModelSwitcher, toggleSettingsModelDropdown, updateStatsButtonVisibility } from "./settings.js";
import { initUpdateUi, rerenderUpdateIfOpen } from "./updater.js";
import { bindFormatControls, defaultFormat, entryFormatLabel, availableFormats, formatLabel, openFormatMenu, formatMenuItems, renderFormatControls, sidecarSuffix } from "./formats.js";
import { closeUsageModal, initUsageUi, openUsageModal, rerenderUsageIfOpen } from "./usage.js";
import { initBatchPassportUi, openBatchPassportConfirm } from "./batchpassport.js";
import { initBatchReview } from "./batchreview.js";
import { initReviewMode, openReviewMode, syncReviewModeButton } from "./reviewmode.js";
import { closeMetaFixModal, countSuspectBooks, entryHasMetaFix, initMetaFixUi, openMetaFixModal, rerenderMetaFixIfOpen, revertMetaFix, startMetaFixTab, stopMetaFixPoll } from "./metafix.js";
import { closeAuthorsModal, initAuthorsUi, loadAuthorsTab, openAuthorsModal, rerenderAuthorsIfOpen, stopAuthorsPoll, syncAuthorsButton } from "./authors.js";
import { initIntegrityUi, openIntegrityTab, rerenderIntegrityIfOpen, stopIntegrityPoll } from "./integrity.js";
import { initRecoveryUi } from "./recovery.js";
import { closeMetaReview, initMetaReviewUi, openMetaReview, rerenderMetaReviewIfOpen } from "./metareview.js";
import { closeBookEdit, initBookEditUi, openBookEdit, rerenderBookEditIfOpen } from "./bookedit.js";
import { copyFormats, openCopyExport } from "./exportcopy.js";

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

// Одна строка под переключателем сценария: меняется вместе с выбором.
const PRESET_DESCRIPTIONS = {
  get fast() { return t("sidebar.presetFastDesc"); },
  get full() { return t("sidebar.presetFullDesc"); },
  get typo() { return t("sidebar.presetTypoDesc"); },
  get custom() { return t("sidebar.presetCustomDesc"); },
};

export function applyPreset(presetId, syncCheckboxes = true) {
  const clean = (presetId === "full" || presetId === "typo" || presetId === "custom") ? presetId : "fast";
  state.preset = clean;
  document.querySelectorAll("[data-preset]").forEach((btn) => {
    const active = btn.dataset.preset === clean;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-checked", String(active));
  });
  if ($("preset-desc")) $("preset-desc").textContent = PRESET_DESCRIPTIONS[clean];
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
  syncTaskControlsUI();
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
  const selected = state.queue.filter(q => state.checkedQueueIds.has(q.id) && q.status !== "running");
  const resume = selected.length && selected.every(q => q.has_checkpoint && q.status !== "done");
  const label = t(resume ? "sidebar.runResume" : "sidebar.runStart");
  const pct = resume && selected.length === 1 ? Math.min(99, Number(selected[0].checkpoint_pct || 0)) : 0;
  $("btn-run-label").textContent = selected.length > 1 ? label + ` (${selected.length})`
    : pct > 0 ? label + ` (${pct}%)` : label;
}

export function setSaveMode(mode, draft = false) {
  const clean = (mode === "sidecar" || mode === "overwrite") ? mode : "library";
  if (draft) {
    if (!state.outputDraft) return;
    state.outputDraft.save_mode = clean;
  } else {
    state.saveMode = clean;
  }
  const shown = state.outputDraft?.save_mode || clean;
  const grp = $("save-mode-group");
  if (grp) {
    grp.classList.toggle("is-sidecar", shown === "sidecar");
    grp.classList.toggle("is-overwrite", shown === "overwrite");
  }
  const btns = {
    library: $("save-library"),
    sidecar: $("save-sidecar"),
    overwrite: $("save-overwrite"),
  };
  Object.entries(btns).forEach(([k, btn]) => {
    if (!btn) return;
    const active = k === shown;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-checked", String(active));
  });
  const hintEl = $("save-mode-hint");
  if (hintEl) {
    const fmt = state.outputDraft?.output_format || defaultFormat();
    const hints = {
      library: t("set.saveHintLib"),
      sidecar: t("set.saveHintSidecar", { suffix: sidecarSuffix(fmt) }),
      overwrite: t("set.saveHintOverwrite"),
    };
    hintEl.textContent = hints[shown] || "";
  }
}

// Формат готовых книг по умолчанию (FB2 / EPUB / AZW3). Для конкретной книги его можно изменить в очереди.
export function setOutputFormat(fmt, persist = false) {
  const id = String(fmt || "fb2").toLowerCase();
  state.settings.output_format = id;
  renderFormatControls();
  setSaveMode(state.saveMode, false);
  renderQueue();
  if (persist && api() && api().save_settings) {
    api().save_settings({ output_format: id }).then((res) => {
      if (res && res.settings) {
        state.settings.output_format = res.settings.output_format || id;
        renderFormatControls();
        setSaveMode(state.saveMode, false);
      }
    });
  }
}

// Меню «Формат…» для выбранных в очереди книг: один формат сразу всем отмеченным.
async function pickQueueFormat(anchorEl) {
  if (!api() || !api().set_queue_output_format) return;
  const ids = Array.from(state.checkedQueueIds);
  if (!ids.length) return;
  const items = formatMenuItems("", { withDefault: true });
  openFormatMenu(anchorEl, items, async (id) => {
    const res = await api().set_queue_output_format(ids, id);
    if (res && res.ok === false && res.message) showToast(res.message, "warn");
    if (res && Array.isArray(res.queue)) state.queue = res.queue;
    renderQueue();
  }, t("sidebar.formatForBooks", { count: ids.length }));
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
      state.authorSuggestions = Number(res.author_suggestions || 0);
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
    showToast(t("lib.dirUpdated"), "ok");
  }
}

// Оттенок обложки без картинки: стабильный по названию (8 монохромных серых тонов из tokens.css)
function libCoverTone(e) {
  return coverTone(e.title, e.author_display, e.author, e.id);
}

// Типографская обложка: инициалы берутся из названия книги (а не из имени файла) и автора
// Обложки в свёрнутой группе грузим сразу (eager): lazy-картинка в схлопнутом блоке не
// загрузится, и первое раскрытие подгружало бы и декодировало их прямо во время анимации.
function libImgAttrs(eager) {
  return eager ? 'loading="eager" decoding="async"' : 'loading="lazy" decoding="async"';
}

// Прогрев декодирования обложек свёрнутых групп в простое: JPEG/PNG декодируется при первой
// отрисовке, и без прогрева это происходило бы прямо в кадрах первой анимации раскрытия.
let libWarmToken = 0;
function warmLibraryCovers(grid) {
  // Оптимизация не должна ломать отрисовку полки: без DOM-метода или при сбое просто выходим.
  if (!grid || typeof grid.querySelectorAll !== "function") return;
  const token = ++libWarmToken;
  let imgs = [];
  try {
    imgs = Array.from(grid.querySelectorAll(".lib-author-group.is-collapsed img")).slice(0, 240);
  } catch (_) {
    return;
  }
  if (!imgs.length) return;
  const idle = window.requestIdleCallback || ((fn) => setTimeout(() => fn({ timeRemaining: () => 8 }), 60));
  let i = 0;
  const step = (deadline) => {
    if (token !== libWarmToken) return;
    let budget = 0;
    while (i < imgs.length && budget < 4 && deadline.timeRemaining() > 4) {
      const img = imgs[i++];
      budget++;
      if (img.isConnected && img.decode) img.decode().catch(() => {});
    }
    if (i < imgs.length) idle(step);
  };
  idle(step);
}

function libCoverHtml(e, authorDisplay, opts) {
  const tone = libCoverTone(e);
  const hasAuthor = authorDisplay && !isPlaceholderAuthor(authorDisplay);
  const initials = computeBookInitials(e.title, hasAuthor ? authorDisplay : "", "");
  const inner = e.cover_url
    ? `<img src="${escapeHtml(e.cover_url)}" alt="" ${libImgAttrs(opts && opts.eager)}>`
    : typoCoverInner({
      title: e.title || t("lib.untitled"),
      author: hasAuthor ? authorDisplay : "",
      initials,
      monoCls: "lib-cover-mono",
      titleCls: "lib-cover-title",
    });
  return `<div class="lib-cover${e.cover_url ? "" : " typo-cover"}" data-tone="${tone}" aria-hidden="true">${inner}</div>`;
}

// «Полка» свёрнутой группы: до 5 обложек выглядывают из-за передней панели (шапки автора),
// со сдвигом и убывающей яркостью. Видна только у свёрнутой группы (CSS), для чтения экранными
// программами скрыта — группу объявляет кнопка шапки.
const LIB_PEEK_MAX = 5;
function libPeekHtml(items) {
  const picks = (items || []).slice(0, LIB_PEEK_MAX);
  if (!picks.length) return "";
  const covers = picks.map((e, i) => {
    const inner = e.cover_url ? `<img src="${escapeHtml(e.cover_url)}" alt="" loading="eager" decoding="async">` : "";
    return `<span class="lib-peek-cover" data-tone="${libCoverTone(e)}" style="--i:${i}">${inner}</span>`;
  }).join("");
  return `<div class="lib-author-peek" aria-hidden="true"><div class="lib-peek-row"><div class="lib-peek-strip">${covers}</div></div></div>`;
}

const selectedWorkFiles = new Map();
const LIB_JUST_DONE_MS = 2600;

export function renderLibraryCardHtml(e, opts = {}) {
  const view = opts.view || state.libView || "list";
  const showAuthor = opts.showAuthor !== false;
  const authorDisplay = normalizeAuthorDisplay(e.author_display || e.author);
  const acceptedN = Number(e.accepted_count || 0);
  const editsText = acceptedN > 0 ? tp("plural.edits", acceptedN) : "";
  // Формат и размер — мелким шрифтом; цена и прочее — в меню «три точки»
  const fileMeta = formatFileSize(e.size_bytes);
  const dateText = formatLibDate(e.updated_at);
  const rowMeta = [fileMeta, dateText].filter(Boolean).join(" · ");
  const metaTitle = [dateText, e.backup_exists ? t("lib.backupTooltip") : "", e.output_path || ""]
    .filter(Boolean)
    .join(" · ");
  const pct = Math.max(0, Math.min(100, Math.round(Number(e.checkpoint_pct || 0))));
  const procPct = Math.max(0, Math.min(100, Math.round(Number(e.processing_pct || 0))));
  const pendingN = Number(e.pending_review_count || 0);
  const fileSaved = Boolean(e.file_saved || e.output_exists);
  const unsaved = Boolean(e.unsaved);
  const isProcessing = Boolean(e.is_processing);
  const isPaused = !isProcessing && e.status !== "done" && e.status !== "error";

  // Бейджи только для того, что требует внимания; нормальные состояния
  // («Готово», «Сохранено», «Копия», «Бесплатно», цена) не показываются.
  const badges = [];
  const reviewLabel = () => statusLabelHtml({ tone: "review", lead: icon("eye", "sm"), text: t("lib.statusReview", { count: pendingN }) });
  if (isProcessing) {
    badges.push(statusLabelHtml({ cls: "is-running", lead: progressRing(procPct, { size: "sm" }), text: t("lib.statusRunning"), pct: procPct }));
  } else if (e.status === "done") {
    if (pendingN > 0) {
      badges.push(reviewLabel());
    } else if (libraryFilters.draft(e)) {
      badges.push(statusLabelHtml({ tone: "warn", cls: "is-draft", lead: icon("pencil", "sm"), text: t("lib.statusDraft"), title: t("lib.statusDraftTitle") }));
    } else if (libraryFilters.done(e)) {
      badges.push(statusLabelHtml({ tone: "ok", cls: "is-ready", lead: icon("check", "sm"), text: t("lib.statusDone") }));
    }
  } else if (e.status === "error") {
    badges.push(statusLabelHtml({ tone: "err", lead: icon("alert", "sm"), text: t("lib.statusError") }));
    if (pendingN > 0) badges.push(reviewLabel());
  } else {
    badges.push(statusLabelHtml({ tone: "warn", cls: "is-paused", lead: progressRing(pct, { size: "sm", paused: true }), text: t("lib.statusPaused"), pct }));
    if (pendingN > 0) badges.push(reviewLabel());
  }
  if (fileSaved && unsaved && !e.is_draft) {
    badges.push(statusLabelHtml({ tone: "warn", cls: "is-unsaved", lead: icon("unsaved", "sm"), text: t("lib.statusUnsaved"), title: t("lib.statusUnsavedTitle") }));
  }
  if (e.missing_files) {
    badges.push(statusLabelHtml({ tone: "err", lead: icon("alert", "sm"), text: t("lib.statusMissing"), title: t("lib.statusMissingTitle") }));
  }
  const hasFormatConflict = Boolean(e.format_conflict && e.format_conflict.conflict_id);
  if (hasFormatConflict) {
    const cFmts = Array.isArray(e.format_conflict.formats) ? e.format_conflict.formats.join(" · ") : "";
    const cTitle = cFmts ? `${t("lib.formatConflictTitle")} (${cFmts})` : t("lib.formatConflictTitle");
    badges.push(`<button class="lib-conflict-badge" type="button" data-lib-action="fix-conflict" title="${escapeHtml(cTitle)}">${icon("alert", "xs")}<span>${escapeHtml(t("lib.formatConflictBadge"))}</span></button>`);
  }
  // «Исправлено» — не метка состояния, а карандаш после названия (подсказка «Было: …»)
  let fixedMark = "";
  if (entryHasMetaFix(e)) {
    const o = (e.metadata_fix && e.metadata_fix.original) || {};
    const was = [o.title, o.author].filter(Boolean).join(" · ") || t("lib.untitled").toLowerCase();
    fixedMark = fixedMarkHtml(t("lib.fixedMark", { was }));
  }

  // Главное действие — контурная кнопка. Вторичные («Правки» для книги на паузе и др.) — в меню «три точки».
  let mainAction = "open";
  let mainLabel = pendingN > 0 ? t("lib.reviewBook", { count: pendingN }) : t("lib.openBook");
  if (isProcessing) {
    mainAction = "return";
    mainLabel = t("lib.btnToProgress");
  } else if (isPaused) {
    mainAction = "resume";
    mainLabel = t("lib.resumeBook");
  }
  const mainBtnHtml = `<button class="btn btn-secondary btn-xs btn-lib-main" type="button" data-lib-action="${mainAction}" aria-label="${escapeHtml(mainLabel)}">${escapeHtml(mainLabel)}</button>`;
  const moreBtnHtml = `<button class="btn btn-ghost btn-xs lib-card-more" type="button" data-lib-action="menu" aria-haspopup="menu" aria-expanded="false" aria-label="${escapeHtml(t("lib.moreMenu"))}" title="${escapeHtml(t("lib.moreMenu"))}">${icon("more", "md")}</button>`;
  const progressHtml = isProcessing
    ? `<span class="lib-progress" style="--p:${(procPct / 100).toFixed(2)}" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${procPct}"></span>`
    : "";
  const cover = libCoverHtml(e, authorDisplay, opts);
  const titleText = e.title || t("lib.untitled");
  const seriesLabel = e.series ? (e.series_no ? `${e.series} · №${e.series_no}` : String(e.series)) : "";
  const subParts = [];
  if (showAuthor && !isPlaceholderAuthor(authorDisplay)) subParts.push(authorDisplay);
  if (seriesLabel) subParts.push(seriesLabel);
  const subText = subParts.join(" · ");
  const showSub = Boolean(subText);

  const filesHtml = workFilesHtml(e);
  const compareButton = e.work_candidate_ids?.length
    ? `<button type="button" class="btn btn-ghost btn-xs lib-compare-link" data-lib-action="compare">${workLabels().compare}</button>` : "";

  if (view === "grid") {
    const tileLabel = pendingN > 0
      ? t("lib.reviewBook", { count: pendingN })
      : (isProcessing ? t("lib.btnProgressShort") : (isPaused ? t("lib.resumeBook") : t("lib.btnEditsShort")));
    const tileBtnHtml = `<button class="btn btn-secondary btn-xs btn-lib-main lib-tile-open" type="button" data-lib-action="${mainAction}" aria-label="${escapeHtml(mainLabel)}" title="${escapeHtml(mainLabel)}">${escapeHtml(tileLabel)}</button>`;
    return `
    <article class="lib-card lib-tile${isProcessing ? " is-processing" : ""}${hasFormatConflict ? " has-format-conflict" : ""}" data-lib-id="${escapeHtml(e.id)}">
      <div class="lib-tile-cover">
        ${cover}
        <div class="lib-tile-dock">
          ${tileBtnHtml}
          ${moreBtnHtml}
        </div>
        ${progressHtml}
      </div>
      <div class="lib-tile-info">
        <div class="lib-titleline"><h3 class="lib-tile-title" title="${escapeHtml(titleText)}">${escapeHtml(titleText)}</h3>${fixedMark}</div>
        <div class="lib-tile-sub${showSub ? "" : " is-empty"}"${showSub ? ` title="${escapeHtml(subText)}"` : ' aria-hidden="true"'}>${escapeHtml(subText)}</div>
        <div class="lib-work-files">${filesHtml}${compareButton}</div>
        <div class="lib-card-badges">${badges.join("")}</div>
      </div>
    </article>
  `;
  }

  return `
    <article class="lib-card lib-row${isProcessing ? " is-processing" : ""}${hasFormatConflict ? " has-format-conflict" : ""}" data-lib-id="${escapeHtml(e.id)}">
      ${cover}
      <div class="lib-row-main">
        <div class="lib-titleline"><h3 class="lib-row-title" title="${escapeHtml(titleText)}">${escapeHtml(titleText)}</h3>${fixedMark}</div>
        <div class="lib-row-line">
          ${showSub ? `<div class="lib-row-sub" title="${escapeHtml(subText)}">${escapeHtml(subText)}</div>` : ""}
          ${compareButton ? `<div class="lib-work-files">${compareButton}</div>` : ""}
        </div>
      </div>
      <div class="lib-row-formats">${filesHtml}</div>
      <div class="lib-row-status lib-card-badges">${badges.join("")}</div>
      <div class="lib-row-edits" title="${escapeHtml(metaTitle)}">
        <span>${editsText ? escapeHtml(editsText) : "—"}</span>
        ${rowMeta ? `<small>${escapeHtml(rowMeta)}</small>` : ""}
      </div>
      <div class="lib-card-actions">
        ${mainBtnHtml}
        ${moreBtnHtml}
      </div>
      ${progressHtml}
    </article>
  `;
}

// ---- Меню «три точки» книги: единое место вторичных действий ----
let libMenuEl = null;
let libMenuCardId = "";
let libMenuAnchor = null;

export function closeLibraryMenu() {
  if (!libMenuEl) return;
  const el = libMenuEl;
  libMenuEl = null;
  libMenuCardId = "";
  if (libMenuAnchor) libMenuAnchor.setAttribute("aria-expanded", "false");
  libMenuAnchor = null;
  el.classList.remove("is-open");
  setTimeout(() => el.remove(), 140);
}

function libraryMenuEntryCost(entry) {
  // Основной источник — журнал расходов (сумма по всем запускам книги); ai_usage — запасной вариант.
  if (entry && entry.ledger_cost_usd != null) {
    const v = Number(entry.ledger_cost_usd);
    if (!Number.isFinite(v) || v <= 0) return "";
    const s = formatCostUsdShort(v, false);
    return entry.ledger_cost_estimate ? `≈${s}` : s;
  }
  const usage = entry && entry.ai_usage;
  if (!usage || Number(usage.total_tokens || 0) <= 0 || usage.is_local) return "";
  const cost = Number(usage.cost_usd);
  if (!Number.isFinite(cost) || cost <= 0) return "";
  return formatCostUsdShort(cost, false);
}

// «Конвертировать в…» — для готовой книги, когда есть из чего выбирать
function canConvertEntry(entry) {
  // Замена результата через рабочий FB2 недоступна в нативном режиме.
  if (entry.pipeline_mode === "native_epub") return false;
  return availableFormats().length > 1 && entry.status === "done" && Boolean(entry.output_exists || entry.file_saved);
}

async function convertLibraryEntry(entryId, anchorEl) {
  const entry = (state.library || []).find((x) => x.id === entryId);
  if (!entry || !api() || !api().convert_library_entry) return;
  const cur = String(entry.out_format || "").toLowerCase();
  const items = availableFormats().map((f) => ({ id: f.id, label: f.label, hint: f.hint, current: f.id === cur }));
  openFormatMenu(anchorEl, items, async (fmt) => {
    if (fmt === cur) return;
    showToast(t("lib.converting", { fmt: formatLabel(fmt) }), "info");
    const res = await api().convert_library_entry(entryId, fmt);
    if (res && res.ok === false) {
      showToast(res.message || t("lib.convertFailed"), "warn");
      return;
    }
    if (res && Array.isArray(res.library)) state.library = res.library;
    renderLibraryShelf();
    showToast(t("lib.convertedToast", { label: formatLabel(fmt) }), "ok");
  }, t("lib.formatOutputTitle"));
}

export function openLibraryMenu(entryId, anchorEl, point = null) {
  const entry = (state.library || []).find((x) => x.id === entryId);
  if (!entry) return;
  const reopenSame = libMenuEl && libMenuCardId === entryId && !point;
  closeLibraryMenu();
  if (reopenSame) return;

  const isProcessing = Boolean(entry.is_processing);
  const cost = libraryMenuEntryCost(entry);
  const items = [];
  if (cost) {
    // Сумма из журнала расходов — за всю жизнь книги (все запуски, проверки названия и автора),
    // поэтому она больше, чем «Статистика обработки», где показан только последний запуск.
    items.push(`<div class="lib-menu-info" role="presentation" title="${escapeHtml(t("lib.menuUsageTitle"))}">${escapeHtml(t("lib.menuUsageTotal", { cost }))}</div>`);
  }
  if (entry.backup_exists) {
    items.push(`<div class="lib-menu-info" role="presentation">${escapeHtml(t("lib.menuBackupPresent"))}</div>`);
  }
  items.push(
    `<button class="lib-menu-item" type="button" role="menuitem" data-menu-action="open" title="${escapeHtml(t("lib.menuOpenBookTitle"))}">${escapeHtml(t("lib.menuOpenBook"))}</button>`,
    `<button class="lib-menu-item" type="button" role="menuitem" data-menu-action="folder" title="${escapeHtml(t("lib.menuShowFolderTitle"))}">${escapeHtml(t("lib.menuShowFolder"))}</button>`,
    `<button class="lib-menu-item" type="button" role="menuitem" data-menu-action="file" title="${escapeHtml(t("lib.menuOpenExternalTitle"))}">${escapeHtml(t("lib.menuOpenExternal"))}</button>`,
    ...copyFormats(entry).map((f) =>
      `<button class="lib-menu-item" type="button" role="menuitem" data-menu-action="add-format-${escapeHtml(f.id)}">${escapeHtml(t("lib.addFormat", { fmt: f.label }))}</button>`),
    ...copyFormats(entry).map((f) =>
      `<button class="lib-menu-item" type="button" role="menuitem" data-menu-action="export-copy-${escapeHtml(f.id)}">${escapeHtml(t("lib.exportCopy", { fmt: f.label }))}</button>`),
    `<button class="lib-menu-item" type="button" role="menuitem" data-menu-action="stats">${escapeHtml(t("lib.menuStats"))}</button>`,
    `<button class="lib-menu-item" type="button" role="menuitem" data-menu-action="usage">${escapeHtml(t("lib.menuUsage"))}</button>`,
    ...(canConvertEntry(entry)
      ? [`<button class="lib-menu-item" type="button" role="menuitem" data-menu-action="convert"${isProcessing ? ` disabled title="${escapeHtml(t("lib.menuConvertDisabled"))}"` : ""}>${escapeHtml(t("lib.menuConvert"))}</button>`]
      : []),
    `<button class="lib-menu-item" type="button" role="menuitem" data-menu-action="edit-meta"${isProcessing ? ` disabled title="${escapeHtml(t("lib.menuEditMetaDisabled"))}"` : ""}>${escapeHtml(t("lib.menuEditMeta"))}</button>`,
    ...(entryHasMetaFix(entry) && !isProcessing
      ? [`<button class="lib-menu-item" type="button" role="menuitem" data-menu-action="revert-meta">${escapeHtml(t("lib.menuRevertMeta"))}</button>`]
      : []),
    '<div class="lib-menu-sep" role="separator"></div>',
    `<button class="lib-menu-item is-danger" type="button" role="menuitem" data-menu-action="remove"${isProcessing ? ` disabled title="${escapeHtml(t("lib.menuRemoveDisabled"))}"` : ""}>${escapeHtml(t("lib.menuRemove"))}</button>`
  );

  mountLibraryMenu(items, entryId, anchorEl, point);
}

// Меню «Добавить» в шапке библиотеки (те же стили и клавиатура, что у меню книги)
export function openLibraryAddMenu(anchorEl) {
  const reopenSame = libMenuEl && libMenuCardId === LIB_ADD_MENU_KEY;
  closeLibraryMenu();
  if (reopenSame) return;
  mountLibraryMenu([
    `<button class="lib-menu-item" type="button" role="menuitem" data-menu-action="add-files">${escapeHtml(t("sidebar.files"))}</button>`,
    `<button class="lib-menu-item" type="button" role="menuitem" data-menu-action="add-folder">${escapeHtml(t("sidebar.folder"))}</button>`,
  ], LIB_ADD_MENU_KEY, anchorEl, null);
}

const LIB_ADD_MENU_KEY = "__add__";

function mountLibraryMenu(items, entryId, anchorEl, point) {
  const menu = document.createElement("div");
  menu.className = "lib-menu";
  menu.setAttribute("role", "menu");
  menu.innerHTML = items.join("");
  document.body.appendChild(menu);

  // Позиция: у кнопки «три точки» или у курсора; не выходит за края окна.
  const rect = menu.getBoundingClientRect();
  const a = anchorEl ? anchorEl.getBoundingClientRect() : null;
  let x = point ? point.x : a ? a.right - rect.width : 8;
  let y = point ? point.y : a ? a.bottom + 4 : 8;
  x = Math.max(8, Math.min(x, window.innerWidth - rect.width - 8));
  if (y + rect.height > window.innerHeight - 8) {
    y = a && !point ? a.top - rect.height - 4 : window.innerHeight - rect.height - 8;
  }
  y = Math.max(8, y);
  menu.style.left = `${x}px`;
  menu.style.top = `${y}px`;
  menu.style.transformOrigin = `${Math.round((a ? a.left + a.width / 2 : (point ? point.x : x)) - x)}px ${y >= (a ? a.bottom : 0) ? "0" : "100%"}`;

  libMenuEl = menu;
  libMenuCardId = entryId;
  libMenuAnchor = anchorEl || null;
  if (libMenuAnchor) libMenuAnchor.setAttribute("aria-expanded", "true");
  requestAnimationFrame(() => menu.classList.add("is-open"));
  const first = menu.querySelector(".lib-menu-item:not(:disabled)");
  if (first && !point) first.focus({ preventScroll: true });

  menu.addEventListener("click", async (ev) => {
    const btn = ev.target.closest("[data-menu-action]");
    if (!btn || btn.disabled) return;
    const id = libMenuCardId;
    const anchor = libMenuAnchor || document.querySelector(`.lib-card[data-lib-id="${CSS.escape(id)}"]`);
    closeLibraryMenu();
    await runLibraryMenuAction(btn.dataset.menuAction, id, anchor);
  });
  menu.addEventListener("keydown", (ev) => {
    const list = Array.from(menu.querySelectorAll(".lib-menu-item:not(:disabled)"));
    const idx = list.indexOf(document.activeElement);
    if (ev.key === "ArrowDown") {
      ev.preventDefault();
      (list[(idx + 1) % list.length] || list[0]).focus();
    } else if (ev.key === "ArrowUp") {
      ev.preventDefault();
      (list[(idx - 1 + list.length) % list.length] || list[0]).focus();
    } else if (ev.key === "Home") {
      ev.preventDefault();
      if (list[0]) list[0].focus();
    } else if (ev.key === "End") {
      ev.preventDefault();
      if (list.length) list[list.length - 1].focus();
    } else if (ev.key === "Tab") {
      closeLibraryMenu();
    }
  });
}

async function runLibraryMenuAction(action, entryId, anchorEl = null) {
  if (action.startsWith("add-format-")) {
    const entry = (state.library || []).find((x) => x.id === entryId);
    const format = entry && copyFormats(entry).find((f) => action === "add-format-" + f.id);
    if (format) openCopyExport(entry, format, anchorEl, showToast, refreshLibraryQuiet);
  } else if (action.startsWith("export-copy-")) {
    const entry = (state.library || []).find((x) => x.id === entryId);
    const format = entry && copyFormats(entry).find((f) => action === "export-copy-" + f.id);
    if (format) openCopyExport(entry, format, anchorEl, showToast);
  } else if (action === "convert") {
    await convertLibraryEntry(entryId, anchorEl);
  } else if (action === "add-files") {
    triggerPickFiles();
  } else if (action === "add-folder") {
    triggerPickFolder();
  } else if (action === "open") {
    await openLibraryBook(entryId);
  } else if (action === "stats") {
    const entry = (state.library || []).find((x) => x.id === entryId);
    if (entry) openBookStatsModal(buildBookStatsFromLibraryEntry(entry));
  } else if (action === "usage") {
    const entry = (state.library || []).find((x) => x.id === entryId);
    if (entry) openUsageModal(entryId, entry.title || "");
  } else if (action === "edit-meta") {
    const entry = (state.library || []).find((x) => x.id === entryId);
    if (entry) openBookEdit(entry);
  } else if (action === "revert-meta") {
    await revertMetaFix(entryId);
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
    openLibDeleteModal(entryId);
  }
}

let pendingLibDeleteId = "";

function closeLibDeleteModal() {
  pendingLibDeleteId = "";
  const modal = $("modal-lib-delete");
  if (modal) modal.classList.add("hidden");
}

function updateLibDeleteOkLabel() {
  const modal = $("modal-lib-delete");
  const btn = $("btn-lib-delete-ok");
  if (!modal || !btn) return;
  const checked = modal.querySelector('input[name="lib-delete-mode"]:checked');
  btn.textContent = checked && checked.value === "files" ? t("libDel.okFiles") : t("libDel.okList");
}

function openLibDeleteModal(entryId) {
  const entry = (state.library || []).find((x) => x.id === entryId);
  if (!entry) return;
  if (entry.is_processing) {
    showToast(t("lib.delProcessingToast"), "warn");
    return;
  }
  const modal = $("modal-lib-delete");
  if (!modal) return;
  pendingLibDeleteId = entryId;
  const title = String(entry.title || entry.filename || t("bstat.bookFallback")).trim();
  const author = String(entry.author_group || entry.author_display || "").trim();
  if ($("lib-delete-book-info")) {
    const book = author && !isPlaceholderAuthor(author) ? `${title} — ${author}` : title;
    $("lib-delete-book-info").textContent = [book, entryFormatLabel(entry), entry.output_path || entry.source_path].filter(Boolean).join(" · ");
  }
  const listRadio = modal.querySelector('input[name="lib-delete-mode"][value="list"]');
  if (listRadio) listRadio.checked = true;
  updateLibDeleteOkLabel();

  const note = $("lib-delete-path-note");
  if (note) {
    const folder = String(entry.book_dir || (state.settings && state.settings.library_dir) || "").trim();
    if (folder) {
      note.innerHTML = `${escapeHtml(t("lib.delFolderNote", { folder: "" }))}<code>${escapeHtml(folder)}</code>`;
      note.classList.remove("hidden");
    } else {
      note.innerHTML = "";
      note.classList.add("hidden");
    }
  }
  modal.classList.remove("hidden");
}

function showRemovalResult(res, deleteFiles, clear) {
  const count = res.deleted_files?.length || 0;
  if (!clear && res.removed === false) {
    showToast(t("lib.alreadyRemoved"), "info");
  } else if (res.errors?.length || res.skipped_files?.length) {
    showToast(t(clear ? "lib.clrPartialWarn" : "lib.delPartialWarn", { count }), "warn");
  } else if (res.skipped_outside?.length) {
    showToast(t("lib.skippedOutside", { count }), "warn");
  } else if (deleteFiles) {
    showToast(t(clear ? "lib.clrFilesDone" : "lib.delFilesDone", { count }), "info");
  } else {
    showToast(t(clear ? "lib.clrListDone" : "lib.delListDone"), "info");
  }
}

async function executeLibDelete(entryId, deleteFiles) {
  if (!entryId || !api() || !api().remove_library_entry) return;
  const res = await api().remove_library_entry(entryId, Boolean(deleteFiles));
  if (res && res.ok) {
    state.library = res.library || [];
    if (!state.library.length) state.libraryOpen = false;
    state.libForceFlip = true;
    renderLibraryShelf();
    updateWorkspaceVisibility();
    showRemovalResult(res, deleteFiles, false);
  } else if (res && res.message) {
    showToast(res.message, "warn");
  }
}

function closeLibClearModal() {
  const modal = $("modal-lib-clear");
  if (modal) modal.classList.add("hidden");
}

function showLibClearStep(step) {
  const s1 = $("lib-clear-step-1");
  const s2 = $("lib-clear-step-2");
  if (s1) s1.classList.toggle("hidden", step !== 1);
  if (s2) s2.classList.toggle("hidden", step !== 2);
}

function openLibClearModal() {
  if (state.running) {
    showToast(t("lib.clrProcessingToast"), "warn");
    return;
  }
  const count = groupLibraryEntries(state.library || []).size;
  if (!count) return;
  const modal = $("modal-lib-clear");
  if (!modal) return;
  if ($("lib-clear-sub")) {
    $("lib-clear-sub").textContent = t("lib.clrSubCount", { count });
  }
  const libDir = String((state.settings && state.settings.library_dir) || "").trim();
  const note = $("lib-clear-path-note");
  if (note) {
    if (libDir) {
      note.innerHTML = `${escapeHtml(t("lib.clrFolderNote", { dir: "" }))}<code>${escapeHtml(libDir)}</code>`;
      note.classList.remove("hidden");
    } else {
      note.innerHTML = "";
      note.classList.add("hidden");
    }
  }
  const listRadio = modal.querySelector('input[name="lib-clear-mode"][value="list"]');
  if (listRadio) listRadio.checked = true;
  showLibClearStep(1);
  modal.classList.remove("hidden");
}

async function executeLibClear(deleteFiles) {
  if (!api() || !api().clear_library) return;
  const res = await api().clear_library(Boolean(deleteFiles));
  if (res && res.ok) {
    state.library = res.library || [];
    state.libraryOpen = false;
    state.libForceFlip = true;
    renderLibraryShelf();
    updateWorkspaceVisibility();
    showRemovalResult(res, deleteFiles, true);
  } else if (res && res.message) {
    showToast(res.message, "warn");
  }
}

const LIB_REDUCED_MOTION = typeof window !== "undefined" && window.matchMedia
  ? window.matchMedia("(prefers-reduced-motion: reduce)")
  : null;

// Позиции карточек до перерисовки — для плавной перестановки (FLIP)
function snapshotLibraryRects(grid) {
  const rects = new Map();
  if (!grid) return rects;
  grid.querySelectorAll(".lib-card[data-lib-id]").forEach((el) => {
    if (el.classList.contains("is-leaving")) return;
    const r = el.getBoundingClientRect();
    if (r.width && r.height) rects.set(el.dataset.libId, r);
  });
  return rects;
}

// Каскадное появление новых карточек (шаг 30 мс, не более 10) и плавный сдвиг остальных
function animateLibraryCards(grid, oldRects, view) {
  if (!grid || (LIB_REDUCED_MOTION && LIB_REDUCED_MOTION.matches)) return;
  let entering = 0;
  grid.querySelectorAll(".lib-card[data-lib-id]").forEach((el) => {
    const prev = oldRects.get(el.dataset.libId);
    if (prev && oldRects.viewKey === view) {
      const now = el.getBoundingClientRect();
      const dx = prev.left - now.left;
      const dy = prev.top - now.top;
      if ((Math.abs(dx) > 1 || Math.abs(dy) > 1) && el.animate) {
        el.animate(
          [{ transform: `translate(${dx}px, ${dy}px)` }, { transform: "translate(0, 0)" }],
          { duration: 200, easing: "cubic-bezier(.2,.8,.2,1)" }
        );
      }
    } else if (entering < 10) {
      el.style.setProperty("--i", String(entering));
      el.classList.add("is-entering");
      entering += 1;
      el.addEventListener("animationend", () => el.classList.remove("is-entering"), { once: true });
    }
  });
}

function syncAuthorDatalist(items) {
  const dl = $("lib-authors-datalist");
  if (!dl) return;
  const counts = new Map();
  for (const e of items || []) {
    const a = String((e && (e.author_group || e.author_display || e.author)) || "").trim();
    if (!a || isPlaceholderAuthor(a)) continue;
    counts.set(a, (counts.get(a) || 0) + 1);
  }
  const sorted = Array.from(counts.keys()).sort((a, b) => {
    const diff = (counts.get(b) || 0) - (counts.get(a) || 0);
    return diff !== 0 ? diff : a.localeCompare(b, "ru");
  });
  dl.innerHTML = sorted.slice(0, 200).map((name) => `<option value="${escapeHtml(name)}"></option>`).join("");
}

function libraryReviewEntries() {
  return (state.library || []).filter(e => e.status === "done" && !e.is_processing
    && !e.has_checkpoint && !state.pendingLibRemove.has(e.id) && Number(e.pending_review_count) > 0);
}

export function renderLibraryShelf() {
  const resume = $("btn-lib-review");
  if (resume) {
    const n = libraryReviewEntries().reduce((sum, e) => sum + Number(e.pending_review_count), 0);
    resume.classList.toggle("hidden", !n);
    resume.textContent = t("rvm.resume", { n });
  }
  // Книги, ожидающие окончания тоста «Отменить», на полке не показываем
  const all = Array.isArray(state.library) ? state.library : [];
  const items = all.filter((x) => !state.pendingLibRemove.has(x.id));
  const works = groupLibraryEntries(items);
  // Завершение обработки: запоминаем момент, чтобы один раз пульсировала точка статуса
  for (const entry of all) {
    if (entry.is_processing) {
      state.libWasProcessing.add(entry.id);
    } else if (state.libWasProcessing.has(entry.id)) {
      state.libWasProcessing.delete(entry.id);
      if (entry.status === "done") state.libJustDone.set(entry.id, Date.now());
    }
  }
  if ($("header-lib-count")) {
    $("header-lib-count").textContent = String(works.size);
  }
  if ($("btn-lib-clear")) {
    $("btn-lib-clear").classList.toggle("hidden", items.length === 0);
    $("btn-lib-clear").disabled = Boolean(state.running);
  }
  syncAuthorsButton(items);
  syncAuthorDatalist(items);
  const suspectN = countSuspectBooks(items);
  const dupN = Number(state.authorSuggestions || 0);
  const totalOrderN = suspectN + dupN;
  if ($("btn-lib-order")) {
    $("btn-lib-order").classList.toggle("hidden", items.length === 0);
  }
  if ($("lib-order-count")) {
    $("lib-order-count").textContent = String(totalOrderN);
    $("lib-order-count").classList.toggle("hidden", totalOrderN === 0);
  }
  if ($("tab-order-passports-count")) {
    $("tab-order-passports-count").textContent = String(suspectN);
    $("tab-order-passports-count").classList.toggle("hidden", suspectN === 0);
  }
  const tidyBanner = $("lib-tidy-banner");
  const tidyMsg = $("lib-tidy-msg");
  const showTidy = !state.tidyBannerDismissed && items.length > 0 && (suspectN > 0 || dupN > 0);
  if (tidyBanner) tidyBanner.classList.toggle("hidden", !showTidy);
  if (showTidy && tidyMsg) {
    if (suspectN > 0 && dupN > 0) {
      tidyMsg.textContent = t("lib.tidyBoth", { authCount: dupN, metaCount: suspectN });
    } else if (suspectN > 0) {
      tidyMsg.textContent = t("lib.tidyMetaOnly", { metaCount: suspectN });
    } else {
      tidyMsg.textContent = t("lib.tidyAuthorsOnly", { authCount: dupN });
    }
  }
  const hero = $("workspace-empty-hero");
  const shelf = $("library-shelf-section");
  const grid = $("lib-grid");
  if (hero) hero.classList.toggle("has-library", items.length > 0);
  if (shelf) shelf.classList.toggle("hidden", items.length === 0);
  if (!items.length || !grid) {
    if (grid) grid.innerHTML = "";
    state.libSig = "";
    return;
  }

  if ($("lib-group-modes")) {
    $("lib-group-modes").querySelectorAll("[data-lib-group]").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.libGroup === state.libGrouping);
    });
  }
  if ($("lib-view-modes")) {
    $("lib-view-modes").querySelectorAll("[data-lib-view]").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.libView === state.libView);
    });
  }

  const filterCounts = { all: works.size };
  for (const [key, matches] of Object.entries(libraryFilters)) {
    filterCounts[key] = Array.from(works.values()).filter(variants => variants.some(matches)).length;
  }
  const filterNames = { all: t("lib.filterAll"), done: t("lib.filterDone"), draft: t("lib.filterDraft"), stopped: t("lib.filterStopped"), review: t("lib.filterReview") };
  // Вкладка с нулевым счётчиком скрыта (кроме «Все» и выбранной в данный момент)
  if (state.libFilter !== "all" && !filterCounts[state.libFilter]) state.libFilter = "all";
  if ($("lib-filters")) {
    $("lib-filters").querySelectorAll("[data-lib-filter]").forEach((btn) => {
      const key = btn.dataset.libFilter;
      if (!filterNames[key]) return;
      const n = filterCounts[key];
      btn.innerHTML = `${escapeHtml(filterNames[key])}<span class="lib-tab-count">${n}</span>`;
      btn.hidden = key !== "all" && n === 0 && key !== state.libFilter;
      const active = key === state.libFilter;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", String(active));
    });
  }
  if ($("lib-search") && document.activeElement !== $("lib-search")) {
    $("lib-search").value = state.libQuery || "";
  }

  const q = String(state.libQuery || "").trim().toLowerCase();
  const filtered = workCards(works, (e) => {
    if (state.libFilter !== "all" && !libraryFilters[state.libFilter](e)) return false;
    if (q) {
      const hay = `${e.title || ""} ${e.author || ""} ${e.author_display || ""} ${e.author_group || ""} ${e.source_path || ""} ${e.output_path || ""} ${entryFormatLabel(e)}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  }, selectedWorkFiles);

  // Анимация нужна при смене раскладки (вид, группировка, фильтр, поиск) и при первом показе полки,
  // но не при каждой перерисовке из-за прогресса обработки.
  const heroVisible = Boolean(hero && !hero.classList.contains("hidden"));
  const sig = `${state.libView}|${state.libGrouping}|${state.libFilter}|${q}`;
  const animate = heroVisible && (sig !== state.libSig || !state.libShelfShown || state.libForceFlip);
  state.libSig = sig;
  state.libShelfShown = heroVisible;
  const flipForced = state.libForceFlip;
  state.libForceFlip = false;
  const oldRects = animate ? snapshotLibraryRects(grid) : new Map();
  oldRects.viewKey = grid.dataset.libViewKey || "";
  const viewKey = `${state.libView}|${state.libGrouping}`;
  // Положения сравниваются только внутри одной раскладки; смена вида/группировки — каскадное появление
  if (oldRects.viewKey !== viewKey && !flipForced) oldRects.clear();
  oldRects.viewKey = viewKey;
  grid.dataset.libViewKey = viewKey;

  if (!filtered.length) {
    grid.innerHTML = `<div class="lib-empty-filtered">${escapeHtml(t("lib.emptyFilter"))}</div>`;
    syncLibCollapseAll();
    return;
  }

  grid.classList.toggle("is-shelf", state.libView === "grid" && state.libGrouping !== "recent");
  const cardOpts = { view: state.libView, showAuthor: state.libGrouping === "recent" };
  const gridClass = state.libView === "grid" ? "lib-cards-grid is-covers" : "lib-cards-grid";
  if (state.libGrouping === "recent") {
    const sorted = [...filtered].sort(
      (a, b) => (normalizeDateMs(b.updated_at) || 0) - (normalizeDateMs(a.updated_at) || 0)
    );
    grid.innerHTML = `<div class="${gridClass}">${sorted.map((e) => renderLibraryCardHtml(e, cardOpts)).join("")}</div>`;
    syncLibCollapseAll();
    if (animate) animateLibraryCards(grid, oldRects, viewKey);
    return;
  }

  // Книги серии без автора переезжают к автору, если тот известен по другой книге этой же серии
  const authorBySeries = new Map();
  for (const item of items) {
    const a = normalizeAuthorDisplay(item.author_group || item.author_display || item.author);
    const s = String(item.series || "").trim().toLowerCase();
    if (s && !isPlaceholderAuthor(a) && !authorBySeries.has(s)) authorBySeries.set(s, a);
  }
  const groups = new Map();
  for (const item of filtered) {
    // author_group — имя автора на полке с учётом слияний («Грошев Н.Г.» → «Николай Грошев»)
    let author = normalizeAuthorDisplay(item.author_group || item.author_display || item.author);
    if (isPlaceholderAuthor(author)) {
      const s = String(item.series || "").trim().toLowerCase();
      if (s && authorBySeries.has(s)) author = authorBySeries.get(s);
    }
    if (!groups.has(author)) groups.set(author, []);
    groups.get(author).push(item);
  }
  // Внутри автора книги серии идут подряд по номеру
  for (const list of groups.values()) {
    if (!list.some((x) => x.series)) continue;
    list.sort((a, b) => {
      const sa = String(a.series || "").toLowerCase();
      const sb = String(b.series || "").toLowerCase();
      if (sa !== sb) return !sa ? 1 : !sb ? -1 : sa.localeCompare(sb, "ru");
      return (Number(a.series_no) || 0) - (Number(b.series_no) || 0);
    });
  }
  const authors = Array.from(groups.keys()).sort((a, b) => {
    if (isPlaceholderAuthor(a)) return 1;
    if (isPlaceholderAuthor(b)) return -1;
    return a.localeCompare(b, "ru");
  });

  grid.innerHTML = authors.map((author) => {
    const groupItems = groups.get(author) || [];
    const collapsed = state.collapsedLibAuthors.has(author);
    return `
      <div class="lib-author-group ${collapsed ? "is-collapsed" : ""}" data-lib-author="${escapeHtml(author)}">
        ${libPeekHtml(groupItems)}
        <button class="lib-author-head" type="button" data-lib-toggle-author="${escapeHtml(author)}" aria-expanded="${String(!collapsed)}">
          <span class="lib-author-name">
            ${icon("chevron-down", "sm", "lib-author-chev")}
            <span>${escapeHtml(author)}</span>
          </span>
          <span class="lib-author-count">${groupItems.length}</span>
        </button>
        <div class="lib-author-body">
          <div class="${gridClass}" style="--cols:${Math.min(groupItems.length, 5)}">${groupItems.map((e) => renderLibraryCardHtml(e, collapsed ? { ...cardOpts, eager: true } : cardOpts)).join("")}</div>
        </div>
      </div>
    `;
  }).join("");
  syncLibCollapseAll();
  if (animate) animateLibraryCards(grid, oldRects, viewKey);
  warmLibraryCovers(grid);
}

// Тумблер «Свернуть / Развернуть все» над полкой: виден только при группировке по авторам.
// Если все показанные группы уже свёрнуты — разворачивает их, иначе сворачивает все.
function syncLibCollapseAll() {
  const wrap = $("lib-collapse-all");
  const btn = $("btn-lib-toggle-all");
  if (!wrap || !btn) return;
  const groups = Array.from(document.querySelectorAll("#lib-grid .lib-author-group"));
  const show = groups.length > 0 && state.libGrouping !== "recent";
  wrap.classList.toggle("hidden", !show);
  if (!show) return;
  const allCollapsed = groups.every((g) => g.classList.contains("is-collapsed"));
  const mode = allCollapsed ? "expand" : "collapse";
  btn.dataset.mode = mode;
  const label = allCollapsed ? t("lib.toggleAllExpand") : t("lib.toggleAllCollapse");
  btn.title = label;
  btn.setAttribute("aria-label", label);
}

function toggleAllLibraryGroups() {
  const groups = Array.from(document.querySelectorAll("#lib-grid .lib-author-group"));
  if (!groups.length) return;
  const collapse = !groups.every((g) => g.classList.contains("is-collapsed"));
  for (const g of groups) {
    const author = g.dataset.libAuthor || t("lib.unknownAuthor");
    if (collapse) state.collapsedLibAuthors.add(author);
    else state.collapsedLibAuthors.delete(author);
    g.classList.toggle("is-collapsed", collapse);
    const head = g.querySelector("[data-lib-toggle-author]");
    if (head) head.setAttribute("aria-expanded", String(!collapse));
  }
  syncLibCollapseAll();
}

export async function openLibraryBook(entryId, options = {}) {
  if (state.xmlUserEdited && !(await flushXmlBeforeSave())) return;
  if (!api() || !api().open_from_library || !entryId) return;
  const reviewOnly = Boolean(state.running && options.reviewOnly !== false);
  const res = await api().open_from_library(entryId, { review_only: reviewOnly });
  if (!res || !res.ok) {
    showToast((res && res.message) || t("lib.openFail"), "warn");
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
      ? t("lib.openedWhileRunning")
      : (res.open_mode === "resume" ? t("lib.openedResume") : t("lib.openedOk")),
    "ok"
  );
  return res;
}

export function renderRunningReturnPill() {
  renderRunPill();
}

export async function returnToProcessing() {
  if (state.xmlUserEdited && !(await flushXmlBeforeSave())) return;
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
  const showingRun = Boolean(state.running && activeQ && (activeQ.status === "running" || (state.runItemId && state.activeId === state.runItemId && activeQ.status !== "pending")));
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
  // Полка появляется заново при возврате из очереди/обработки — тогда строки снова плавно проявляются
  if (mode !== "empty") state.libShelfShown = false;
  else if (!state.libShelfShown && !state.libraryDirty) {
    state.libraryDirty = true;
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
  {
    // Флаги черновика активной книги в очереди следуют за предпросмотром (сохранение, правки).
    const q0 = state.queue.find((x) => x.id === state.activeId);
    const pv0 = state.activePreview;
    if (q0 && pv0 && pv0.id === q0.id && typeof pv0.finalized === "boolean") {
      q0.finalized = pv0.finalized;
      q0.unsaved = Boolean(pv0.unsaved);
    }
  }
  syncSaveAllReadyButton();
  syncReviewModeButton();
  if (state.running) {
    const activeQRunning = state.queue.find((x) => x.id === state.activeId);
    const isViewingRunning = isActiveBookProcessing();
    $("telemetry-strip").classList.remove("hidden");
    $("tel-progress-wrap").classList.toggle("hidden", !isViewingRunning);
    if ($("live-batch-strip")) $("live-batch-strip").classList.toggle("hidden", !isViewingRunning);
    if (isViewingRunning) {
      return;
    }
    if (activeQRunning && activeQRunning.status === "pending") {
      $("tel-dot").className = "tel-dot";
      $("tel-title").textContent = t("proc.telQueued", { title: activeQRunning.book_title || activeQRunning.name });
      $("tel-pct").textContent = "0%";
      const sb = $("btn-save-book");
      if (sb) sb.disabled = true;
      return;
    }
    if (activeQRunning) {
      const bookTitle = activeQRunning.book_title || activeQRunning.name || t("bstat.bookFallback");
      if (activeQRunning.status === "done") {
        $("tel-dot").className = "tel-dot is-done";
        $("tel-title").textContent = t("proc.telDone", { title: bookTitle });
        $("tel-pct").textContent = "100%";
      } else if (activeQRunning.status === "error") {
        $("tel-dot").className = "tel-dot is-error";
        $("tel-title").textContent = t("proc.telErr", { title: bookTitle });
      } else {
        $("tel-dot").className = "tel-dot is-stopped";
        $("tel-title").textContent = t("proc.telPaused", { title: bookTitle });
      }
    }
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
  const unsaved = Boolean(pv ? (pv.unsaved || state.xmlUserEdited) : activeQ?.unsaved);
  let pendingCount = 0;
  if (pv && Array.isArray(pv.edits)) {
    for (const c of pv.edits) {
      if (c && c.decision === "pending") pendingCount += 1;
    }
  } else if (pv) {
    pendingCount = Number(pv.pending_review_count || 0);
  }
  // Единственная кнопка сохранения, три состояния:
  //  • «Сохранить книгу» (акцент) — черновик, правки не в файле или остались спорные правки;
  //  • «Сохранить книгу ●» — книга уже сохранена, но после этого появились правки;
  //  • «Сохранено» с галочкой (спокойная) — только финализирована, без правок после и без спорных мест.
  const finalized = Boolean(pv ? pv.finalized : activeQ?.finalized);
  $("btn-open-folder")?.classList.toggle("hidden", !finalized);
  const savedState = Boolean(pv && canSave && finalized && pv.saved_current && !unsaved && pendingCount === 0);
  saveBtn.classList.remove("hidden");
  saveBtn.disabled = savedState || !canSave || !activeQ || isActiveBookProcessing();
  saveBtn.setAttribute("aria-disabled", String(saveBtn.disabled));
  saveBtn.classList.toggle("btn-primary", !savedState);
  saveBtn.classList.toggle("btn-secondary", savedState);
  saveBtn.classList.toggle("is-dirty", Boolean(finalized && unsaved));
  saveBtn.classList.toggle("is-saved", savedState);
  saveBtn.innerHTML = savedState
    ? `${t("rev.savedCheck")}${icon("check", "xs")}`
    : escapeHtml(finalized && unsaved ? t("rev.saveBookDot") : t("rev.saveBook"));
  saveBtn.title = !canSave
    ? t("rev.saveNeedRunTitle")
    : (savedState
      ? t("rev.saveAllWrittenTitle")
      : (pendingCount > 0
        ? t("rev.savePendingTitle", { n: pendingCount })
        : (finalized ? t("rev.saveChangedAfterTitle") : t("rev.saveDraftTitle"))));
  if (finalized && pv?.save_target && pv.output_modified_ms) {
    const when = new Date(pv.output_modified_ms).toLocaleString(getLang(), {
      dateStyle: "short", timeStyle: "medium",
    });
    saveBtn.title += "\n" + t("rev.outputModified", { when }) + "\n" + pv.save_target;
  }
  syncPassportChip(activeQ, pv);
  $("btn-tel-save").classList.add("hidden");
  updateStatsButtonVisibility();

  if (activeQ && (activeQ.status === "stopped" || (activeQ.has_checkpoint && activeQ.status !== "done"))) {
    const pct = Math.max(0, Math.min(99, Number(activeQ.checkpoint_pct || 0)));
    $("telemetry-strip").classList.remove("hidden");
    $("tel-dot").className = "tel-dot is-stopped";
    $("tel-title").textContent = activeQ.status === "stopped"
      ? (pct > 0 ? t("proc.pausedAtPct", { pct }) : t("proc.pausedGeneric"))
      : (pct > 0 ? t("proc.canResumePct", { pct }) : t("proc.canResumeGeneric"));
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
    const aiOc = itemAiOutcome(activeQ);
    const aiIncomplete = Boolean(aiOc && (aiOc.state === "done_no_ai" || aiOc.state === "partial"));
    $("telemetry-strip").classList.remove("hidden");
    $("tel-dot").className = `tel-dot ${aiIncomplete ? "is-stopped" : "is-done"}`;
    const outcome = aiOc ? aiOutcomeTitle(aiOc, usedAi) : t(usedAi ? "res.doneWithAiLabel" : "res.doneNoAiLabel");
    $("tel-title").textContent = aiIncomplete ? outcome
      : !finalized ? t("lib.statusDraftTitle") : unsaved ? t("lib.statusUnsaved") : outcome;
    syncAiOutcomeBanner(activeQ);
    $("btn-tel-stages").classList.remove("hidden");
    // «100%» рядом с «Частично вычитано» путает: у неполного итога вместо числа — подпись «Этапы».
    $("tel-pct").textContent = aiIncomplete ? t("ai.outcome.stages") : "100%";
    $("tel-progress-wrap").classList.add("hidden");
    $("tel-progress-bar").style.width = "100%";
    return;
  }

  if (activeQ && activeQ.status === "error") {
    $("telemetry-strip").classList.remove("hidden");
    $("tel-dot").className = "tel-dot is-stopped";
    $("tel-title").textContent = activeQ.status_label || t("proc.telErrDefault");
    $("btn-tel-stages").classList.add("hidden");
    $("tel-progress-wrap").classList.add("hidden");
    return;
  }

  $("telemetry-strip").classList.add("hidden");
  $("tel-dot").className = "tel-dot";
  $("tel-title").textContent = t("proc.telReadyToView");
  $("tel-pct").textContent = "0%";
  $("tel-progress-bar").style.width = "0%";
  $("tel-progress-wrap").classList.add("hidden");
  $("tel-stepper-collapse").classList.add("hidden");
  $("btn-tel-stages").setAttribute("aria-expanded", "false");
  syncIdleStepper();
}

/** Плашка паспорта в шапке ревью: «Автор · Название · Серия · Формат»; по клику — окно «Данные книги». */
function syncPassportChip(activeQ, pv) {
  const chip = $("btn-passport-chip");
  if (!chip) return;
  const passport = pv && pv.passport;
  const show = Boolean(activeQ && pv && passport && activeQ.status === "done");
  chip.classList.toggle("hidden", !show);
  if (!show) return;
  const text = passportChipText(passport, activeQ);
  const label = $("passport-chip-text");
  if (label) label.textContent = text;
  chip.title = `${text}\n${t("rev.passportTitle")}`;
  chip.disabled = isActiveBookProcessing();
  chip.classList.toggle("is-verified", Boolean(passport.verified));
}

/** Книги очереди, которые можно сохранить пакетом: обработаны, не сохранены, без спорных правок. */
function readyToSaveIds() {
  return (state.queue || []).filter((q) => q && q.status === "done" && !q.in_current_run
    && (!q.finalized || q.unsaved) && Number(q.pending_review_count || 0) === 0).map(q => q.id);
}

function syncSaveAllReadyButton() {
  const bar = $("queue-save-all-bar");
  if (!bar) return;
  const n = readyToSaveIds().length;
  const doneCount = (state.queue || []).filter((q) => q && q.status === "done" && !q.in_current_run).length;
  bar.classList.toggle("hidden", doneCount < 1);
  const saveBtn = $("btn-save-all-ready");
  if (saveBtn) saveBtn.classList.toggle("hidden", n < 1);
  const lbl = $("btn-save-all-ready-label");
  if (lbl) lbl.textContent = n > 1 ? t("sidebar.saveAllReadyN", { n }) : t("sidebar.saveAllReady");
}

const TOAST_KINDS = new Set(["info", "ok", "warn", "error"]);
const TOAST_LIFETIME_MS = { info: 4200, ok: 4200, warn: 6500, error: 0 };

export function showToast(text, kind = "info", action = null) {
  const stack = $("toast-stack");
  const k = TOAST_KINDS.has(kind) ? kind : "info";
  // Пока виден баннер «Нет связи», тот же смысл тостом не дублируем.
  if (isConnectionLost() && (/^Нет связи с приложением/.test(String(text || "")) || /^Lost connection to the app/.test(String(text || "")))) return;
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
    close.setAttribute("aria-label", t("upd.closeAria"));
    close.innerHTML = icon("close", "sm");
    close.addEventListener("click", dismiss);
    el.appendChild(close);
  }
  stack.appendChild(el);
  let life = TOAST_LIFETIME_MS[k];
  if (life && action) life += 2300;
  if (life) setTimeout(dismiss, life);
}

/** Баннер: обычный (одна строка) или «ИИ» (parts: заголовок, причина, сворачиваемое «Подробнее»). */
export function showAlert(text, showSettingsBtn = true, { retryIds = null, kind = "", parts = null } = {}) {
  const isAi = Boolean(parts);
  $("alert-text").textContent = isAi ? parts.text : text;
  const titleEl = $("alert-title");
  titleEl.textContent = isAi ? parts.title : "";
  titleEl.classList.toggle("hidden", !isAi);
  const details = $("alert-details");
  const more = $("btn-alert-more");
  details.textContent = isAi ? parts.details : "";
  details.classList.add("hidden");
  more.classList.toggle("hidden", !isAi || !parts.details);
  more.setAttribute("aria-expanded", "false");
  more.textContent = t("ai.banner.more");
  const settingsBtn = $("btn-alert-settings");
  settingsBtn.dataset.i18n = isAi ? "ai.banner.changeModel" : "alert.openAiSettings";
  settingsBtn.textContent = t(settingsBtn.dataset.i18n);
  settingsBtn.classList.toggle("btn-secondary", !isAi);
  settingsBtn.classList.toggle("btn-ghost", isAi);
  settingsBtn.classList.toggle("hidden", isAi ? false : !showSettingsBtn);
  $("alert-banner").classList.toggle("is-ai", isAi);
  const retryBtn = $("btn-alert-retry-ai");
  if (retryBtn) {
    retryBtn.classList.toggle("hidden", !retryIds || !retryIds.length);
    retryBtn.dataset.retryIds = retryIds ? retryIds.join(",") : "";
  }
  $("alert-banner").dataset.kind = kind;
  $("alert-banner").classList.remove("hidden");
}

export function hideAlert() {
  $("alert-banner").classList.add("hidden");
}

/** Баннер «ИИ» активной книги: согласован с заголовком (одно состояние на книгу). */
function syncAiOutcomeBanner(activeQ) {
  const banner = $("alert-banner");
  if (!banner) return;
  const o = activeQ && activeQ.status === "done" ? itemAiOutcome(activeQ) : null;
  const incomplete = o && (o.state === "done_no_ai" || o.state === "partial");
  if (incomplete) {
    showAlert("", true, { retryIds: activeQ.can_retry_ai ? [activeQ.id] : null, kind: "ai", parts: aiBannerParts(o) });
  } else if (banner.dataset.kind === "ai") {
    hideAlert();
  }
}

// Подсветка XML-синтаксиса (монохромная, быстрая)

export function syncTaskControlsUI() {
  const useAi = Boolean(state.settings.use_ai);
  $("tasks-ai-group").classList.toggle("is-ai-off", !useAi);
  const prEnabled = useAi && $("chk-ai-proofread").checked;
  const prRow = $("proofread-mode-row");
  // «Вычитка» относится только к режимам с ИИ. В «Без ИИ» строка невидима, но место за ней
  // сохраняется — иначе панель меняет высоту, появляется скроллбар и всё прыгает.
  prRow.classList.toggle("is-ghost", !useAi);
  prRow.classList.toggle("is-dimmed", !prEnabled);
  syncParallelBooksUI(state.settings && state.settings.max_parallel_books);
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
  return summary.errors ? t("imp.errorsCount", { base, count: formatNumberRu(summary.errors) }) : base;
}

// Тост результата импорта: при M > 0 добавляется действие «Подробнее» (открывает отчёт).
function showImportResultToast(res, added, summary, kind = "ok") {
  const notAdded = importNotAdded(summary);
  const text = TERMS.importSummary(added, notAdded);
  if (notAdded > 0 && summary.issues.length) {
    showToast(text, kind, { label: t("proc.importDetails"), onClick: () => renderImportReport(res) });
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
  ["rejected", t("imp.kindRejected")],
  ["skipped", t("imp.kindSkipped")],
  ["error", t("imp.kindError")],
  ["warning", t("imp.kindWarning")],
];

function importGroupKey(item) {
  const kind = String((item && item.kind) || "error");
  return IMPORT_GROUPS.some(([key]) => key === kind) ? kind : "error";
}

function importItemFallback(kind) {
  if (kind === "skipped") return t("imp.reasonSkipped");
  if (kind === "rejected") return t("imp.reasonRejected");
  if (kind === "warning") return t("imp.reasonWarning");
  return t("imp.reasonError");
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
  name.textContent = item.name || item.path || t("lib.untitled");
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
    btn.textContent = t("imp.openInLib");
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
    toggle.textContent = t("proc.importDetails");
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
  title.textContent = t("imp.title");
  const close = document.createElement("button");
  close.type = "button";
  close.className = "import-report__close";
  close.innerHTML = icon("close", "sm");
  close.setAttribute("aria-label", t("imp.closeAria"));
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

// Единое состояние импорта книг (picker, folder, drop, browser upload, SSE).
function announceImportStatus(msg) {
  const el = $("import-live-status");
  if (!el) return;
  let text = String(msg || "").trim();
  if (!text) {
    el.textContent = "";
    return;
  }
  if (text === state.importLiveLastMsg) text += "\u00A0";
  state.importLiveLastMsg = text;
  el.textContent = text;
}

function getAggregatedImportState() {
  const batches = state.importBatches;
  if (!batches || batches.size === 0) return null;
  let phase = "importing";
  let processed = 0;
  let total = 0;
  let hasTotal = false;
  let added = 0;
  let found = 0;
  for (const b of batches.values()) {
    if (b.phase === "scanning") phase = "scanning";
    else if (b.phase === "uploading" && phase !== "scanning") phase = "uploading";
    processed += Number(b.processed || 0);
    added += Number(b.added || 0);
    found += Number(b.found || 0);
    if (b.total != null && Number(b.total) > 0) {
      total += Number(b.total);
      hasTotal = true;
    }
  }
  return {
    phase,
    processed,
    total: hasTotal ? total : null,
    added,
    found,
  };
}

export function renderImportIndicator() {
  const agg = getAggregatedImportState();
  const active = Boolean(agg);
  const qBar = $("queue-import-bar");
  const qText = $("queue-import-text");
  const qProg = $("queue-import-progress");
  const hStatus = $("hero-import-status");
  const hText = $("hero-import-text");
  const hProg = $("hero-import-progress");
  const hZone = $("hero-dropzone");

  if (!active) {
    if (qBar) {
      qBar.classList.add("hidden");
      qBar.setAttribute("aria-hidden", "true");
    }
    if (hStatus) {
      hStatus.classList.add("hidden");
      hStatus.setAttribute("aria-hidden", "true");
    }
    if (hZone) hZone.classList.remove("is-importing");
    return;
  }

  let label = t("imp.importing");
  if (agg.phase === "scanning") {
    label = agg.found > 0 ? t("imp.scanningCount", { count: agg.found }) : t("imp.scanning");
  } else if (agg.phase === "uploading") {
    label = t("imp.uploading");
  } else if (agg.total != null && agg.total > 1) {
    label = t("imp.importingProgress", { done: Math.min(agg.processed, agg.total), total: agg.total });
  }

  const showBar = agg.phase === "importing" && agg.total != null && agg.total > 1;
  const pctVal = showBar ? Math.max(0, Math.min(1, agg.processed / agg.total)) : 0;

  if (qBar) {
    qBar.classList.remove("hidden");
    qBar.setAttribute("aria-hidden", "false");
  }
  if (qText) qText.textContent = label;
  if (qProg) {
    qProg.classList.toggle("hidden", !showBar);
    if (showBar) qProg.value = pctVal;
  }

  const inEmptyHero = state.queue.length === 0 && !(Array.isArray(state.library) && state.library.length > 0);
  if (hZone) hZone.classList.toggle("is-importing", inEmptyHero);
  if (hStatus) {
    hStatus.classList.toggle("hidden", !inEmptyHero);
    hStatus.setAttribute("aria-hidden", String(!inEmptyHero));
  }
  if (hText) hText.textContent = label;
  if (hProg) {
    hProg.classList.toggle("hidden", !showBar);
    if (showBar) hProg.value = pctVal;
  }
}

export function startImportBatch(batchId, info = {}) {
  const id = String(batchId || `imp_local_${Date.now()}`);
  if (!state.importBatches) state.importBatches = new Map();
  if (state.completedImportBatches && state.completedImportBatches.has(id)) return id;
  const wasEmpty = state.importBatches.size === 0;
  state.importBatches.set(id, {
    id,
    phase: info.phase || "importing",
    total: info.total != null ? Number(info.total) : null,
    processed: Number(info.processed || 0),
    added: Number(info.added || 0),
    found: Number(info.found || 0),
    startedAt: Date.now(),
  });
  if (wasEmpty) announceImportStatus(t("imp.importing"));
  if (state.queue.length === 0) renderQueue();
  renderImportIndicator();
  return id;
}

export function updateImportBatch(batchId, patch = {}) {
  if (!batchId || !state.importBatches) return;
  let cur = state.importBatches.get(batchId);
  if (!cur) {
    if (state.completedImportBatches && state.completedImportBatches.has(batchId)) return;
    startImportBatch(batchId, patch);
    cur = state.importBatches.get(batchId);
    if (!cur) return;
  }
  if (patch.phase) cur.phase = patch.phase;
  if (patch.total !== undefined && patch.total !== null) cur.total = Number(patch.total);
  if (patch.processed !== undefined) cur.processed = Number(patch.processed);
  if (patch.added !== undefined) cur.added = Number(patch.added);
  if (patch.found !== undefined) cur.found = Number(patch.found);
  renderImportIndicator();
}

export function markImportBatchCompleted(batchId) {
  const id = String(batchId || "");
  if (state.importBatches && id) state.importBatches.delete(id);
  if (id && state.completedImportBatches) {
    if (state.completedImportBatches.has(id)) return false;
    state.completedImportBatches.add(id);
    if (state.completedImportBatches.size > 100) {
      const first = state.completedImportBatches.values().next().value;
      if (first) state.completedImportBatches.delete(first);
    }
  }
  renderImportIndicator();
  if (state.queue.length === 0) renderQueue();
  return true;
}

export function finishImportBatch(batchId, result, opts = {}) {
  const id = String(batchId || (result && result.batch_id) || "");
  const isNewCompletion = id ? markImportBatchCompleted(id) : true;
  if (!state.importBatches || state.importBatches.size === 0) {
    announceImportStatus("");
  }
  if (!isNewCompletion) return false;
  if (opts.cancelled) return true;
  return true;
}

function applyImportSuccess(res, added, summary) {
  if (res && res.batch_id) finishImportBatch(res.batch_id, res);
  state.queue = res.queue || [];
  if (!state.running) {
    state.libraryOpen = false;
    state.lastRunResult = null;
    state.workspaceForceReview = false;
    state.activeId = res.active_id;
    renderQueue();
    if (res.preview && res.preview.ok) {
      applyPreviewPayload(res.preview);
      syncResumePreviewDisplay(res.preview, res.preview.id || state.activeId);
    } else clearPreview(false);
  } else {
    renderQueue();
  }
  if (summary.issues.length) renderImportReport(res);
  showImportResultToast(res, added, summary, "ok");
}

export async function triggerPickFiles() {
  if (state.xmlUserEdited && !(await flushXmlBeforeSave())) return;
  if (!api()) return;
  let res = null;
  try {
    res = await api().pick_files();
  } catch (_e) {
    showToast(t("proc.importAddFail"), "warn");
    return;
  }
  if (!res) {
    showToast(t("proc.importAddFail"), "warn");
    return;
  }
  if (res.cancelled) {
    if (res.batch_id) finishImportBatch(res.batch_id, res, { cancelled: true });
    return;
  }
  if (res.ok === false) {
    if (res.batch_id) finishImportBatch(res.batch_id, res);
    const issues = collectImportIssues(res);
    if (issues.length) renderImportReport(res);
    showToast(res.message || t("proc.importAddFail"), "warn");
    return;
  }
  const summary = buildImportSummary(res);
  const added = Number(res.added || 0) || 0;
  if (res.batch_id && !finishImportBatch(res.batch_id, res)) return;
  if (added > 0) {
    applyImportSuccess(res, added, summary);
  } else if (summary.issues.length) {
    renderImportReport(res);
    showImportResultToast(res, 0, summary, "warn");
  } else {
    showToast(t("proc.importAddFail"), "warn");
  }
}

export async function triggerPickFolder() {
  if (state.xmlUserEdited && !(await flushXmlBeforeSave())) return;
  if (!api()) return;
  let res = null;
  try {
    res = await api().pick_folder();
  } catch (_e) {
    showToast(t("imp.folderAddFail"), "warn");
    return;
  }
  if (!res) {
    showToast(t("imp.folderAddFail"), "warn");
    return;
  }
  if (res.cancelled) {
    if (res.batch_id) finishImportBatch(res.batch_id, res, { cancelled: true });
    return;
  }
  if (res.ok === false) {
    if (res.batch_id) finishImportBatch(res.batch_id, res);
    // Ошибка сервера: не очищаем текущую очередь и не показываем ложное «не найдено».
    const issues = collectImportIssues(res);
    if (issues.length) renderImportReport(res);
    showToast(res.message || t("imp.folderReadFail"), "warn");
    return;
  }
  const summary = buildImportSummary(res);
  const added = Number(res.added || 0) || 0;
  if (res.batch_id && !finishImportBatch(res.batch_id, res)) return;
  state.queue = res.queue || [];
  if (!state.running) {
    if (added > 0) {
      state.libraryOpen = false;
      state.lastRunResult = null;
      state.workspaceForceReview = false;
    }
    state.activeId = res.active_id;
    renderQueue();
    if (res.preview && res.preview.ok) {
      applyPreviewPayload(res.preview);
      syncResumePreviewDisplay(res.preview, res.preview.id || state.activeId);
    } else if (added > 0) clearPreview(false);
  } else {
    renderQueue();
  }
  if (added > 0) {
    if (summary.issues.length) renderImportReport(res);
    showImportResultToast(res, added, summary, "ok");
  } else if (summary.issues.length) {
    renderImportReport(res);
    showToast(t("proc.importNoSupported"), "info");
  } else {
    showToast(t("proc.importNoSupported"), "info");
  }
}

// Браузерный drag-and-drop: загружаем файлы через multipart-эндпоинт (как uploadViaInput).
async function uploadDroppedFiles(files) {
  if (state.xmlUserEdited && !(await flushXmlBeforeSave())) return;
  if (!files || !files.length) return;
  const localBatchId = startImportBatch(`upload_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`, {
    phase: "uploading",
    total: files.length,
  });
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
          ? t("api.err500")
          : t("imp.uploadFail");
      }
    }
  } catch (_e) {
    finishImportBatch(localBatchId, null);
    showToast(t("api.offline"), "warn");
    return;
  }
  finishImportBatch(localBatchId, data);
  if (Array.isArray(data.upload_issues) && !Array.isArray(data.issues)) {
    data.issues = data.upload_issues;
  }
  if (data.cancelled) return;
  if (data.ok === false) {
    const issues = collectImportIssues(data);
    if (issues.length) renderImportReport(data);
    showToast(data.message || t("proc.importAddFail"), "warn");
    return;
  }
  const summary = buildImportSummary(data);
  const added = Number(data.added || 0) || 0;
  if (data.batch_id && !finishImportBatch(data.batch_id, data)) return;
  if (added > 0) {
    applyImportSuccess(data, added, summary);
  } else if (summary.issues.length) {
    renderImportReport(data);
    showImportResultToast(data, 0, summary, "warn");
  } else {
    showToast(t("proc.importAddFail"), "warn");
  }
}

export async function retryItemSave(itemId, triggerBtn = null) {
  if (state.running || !itemId || !api() || !api().retry_item_save) return;
  if (triggerBtn) triggerBtn.disabled = true;
  try {
    const res = await api().retry_item_save(itemId);
    if (res && Array.isArray(res.queue)) state.queue = res.queue;
    if (res && Array.isArray(res.library)) {
      state.library = res.library;
      state.libraryDirty = true;
    }
    if (res && res.ok) {
      if (state.activeId === itemId && res.preview && res.preview.ok) {
        applyPreviewPayload(res.preview);
      }
      renderQueue();
      renderLibraryShelf();
      showToast(res.message || t("rev.savedToast"), "ok");
    } else {
      renderQueue();
      showToast((res && res.message) || t("rev.saveFailToast"), "warn");
    }
  } finally {
    if (triggerBtn) triggerBtn.disabled = false;
  }
}

// One request at a time. Never read a different book from the delayed input callback.
export async function flushXmlBeforeSave(id = state.activeId, silent = false) {
  if (id !== state.activeId) return false;
  clearTimeout(state.xmlDebounce);
  state.xmlDebounce = null;
  while (state.xmlUserEdited && id === state.activeId) {
    const editor = $("xml-editor");
    const xml = editor.value;
    if (!id || !xml.trim()) {
      if (!silent) showToast(t("xml.applyBeforeSaveFail"), "warn");
      return false;
    }
    if (!state.xmlRequest) {
      const promise = api().live_edit_xml(id, xml).catch(() => null);
      state.xmlRequest = { id, xml, promise };
    }
    const request = state.xmlRequest;
    const result = await request.promise;
    if (state.xmlRequest === request) state.xmlRequest = null;
    if (state.activeId !== id) return false;
    if (request.id !== id || request.xml !== editor.value) {
      if (silent) return false;
      continue;
    }
    if (!result?.ok || result.id !== id) {
      if (!silent) showToast(result?.message || t("xml.applyBeforeSaveFail"), "warn");
      return false;
    }
    if (state.xmlUserEdited) {
      state.xmlUserEdited = false;
      applyPreviewPayload(result);
    }
  }
  return id === state.activeId;
}

export async function executeClearQueue() {
  if (!(await flushXmlBeforeSave())) return;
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
    $("tel-title").textContent = t("proc.telReadyToView");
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
          showToast(t("qm.modelsLoaded", { count: (res.models || []).length }), "ok");
        } else {
          showToast((res && res.message) || t("qm.modelsLoadFailed"), "warn");
        }
      } finally {
        btn.disabled = false;
        btn.textContent = t("qm.refresh");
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
        showToast(t("qm.modelSelected", { name: formatShortModelName(modelId) }), "ok");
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
    $("btn-return-processing").addEventListener("click", toggleRunPopover);
  }
  bindLibraryTrash((entries) => {
    state.library = entries;
    state.libForceFlip = true;
    renderLibraryShelf();
    updateWorkspaceVisibility();
  });
  if ($("btn-open-lib-root")) {
    $("btn-open-lib-root").addEventListener("click", async () => {
      if (api() && api().open_library_root) await api().open_library_root();
    });
  }
  if ($("btn-lib-clear")) {
    $("btn-lib-clear").addEventListener("click", openLibClearModal);
  }
  if ($("modal-lib-delete")) {
    $("modal-lib-delete").addEventListener("change", (ev) => {
      if (ev.target && ev.target.name === "lib-delete-mode") updateLibDeleteOkLabel();
    });
    $("modal-lib-delete").addEventListener("click", (ev) => {
      if (ev.target === $("modal-lib-delete")) closeLibDeleteModal();
    });
  }
  if ($("btn-close-lib-delete")) $("btn-close-lib-delete").addEventListener("click", closeLibDeleteModal);
  if ($("btn-lib-delete-cancel")) $("btn-lib-delete-cancel").addEventListener("click", closeLibDeleteModal);
  if ($("btn-lib-delete-ok")) {
    $("btn-lib-delete-ok").addEventListener("click", async () => {
      const id = pendingLibDeleteId;
      const modal = $("modal-lib-delete");
      const checked = modal ? modal.querySelector('input[name="lib-delete-mode"]:checked') : null;
      const deleteFiles = Boolean(checked && checked.value === "files");
      closeLibDeleteModal();
      await executeLibDelete(id, deleteFiles);
    });
  }
  if ($("modal-lib-clear")) {
    $("modal-lib-clear").addEventListener("click", (ev) => {
      if (ev.target === $("modal-lib-clear")) closeLibClearModal();
    });
  }
  if ($("btn-close-lib-clear")) $("btn-close-lib-clear").addEventListener("click", closeLibClearModal);
  if ($("btn-lib-clear-cancel")) $("btn-lib-clear-cancel").addEventListener("click", closeLibClearModal);
  if ($("btn-lib-clear-back")) {
    $("btn-lib-clear-back").addEventListener("click", () => showLibClearStep(1));
  }
  if ($("btn-lib-clear-next")) {
    $("btn-lib-clear-next").addEventListener("click", () => {
      const modal = $("modal-lib-clear");
      const checked = modal ? modal.querySelector('input[name="lib-clear-mode"]:checked') : null;
      const deleteFiles = Boolean(checked && checked.value === "files");
      const count = groupLibraryEntries(state.library || []).size;
      const libDir = String((state.settings && state.settings.library_dir) || "").trim();
      const box = $("lib-clear-confirm-box");
      if (box) box.classList.toggle("is-danger", deleteFiles);
      const msg = $("lib-clear-confirm-msg");
      if (msg) {
        if (deleteFiles) {
          const where = libDir ? t("lib.clrConfirmWhere", { dir: libDir }) : t("lib.clrConfirmWhereDefault");
          msg.textContent = t("lib.clrConfirmFiles", { count, where });
        } else {
          msg.textContent = t("lib.clrConfirmList", { count });
        }
      }
      const okBtn = $("btn-lib-clear-ok");
      if (okBtn) okBtn.textContent = deleteFiles ? t("libClr.filesTitle") : t("libClr.listTitle");
      showLibClearStep(2);
    });
  }
  if ($("btn-lib-clear-ok")) {
    $("btn-lib-clear-ok").addEventListener("click", async () => {
      const modal = $("modal-lib-clear");
      const checked = modal ? modal.querySelector('input[name="lib-clear-mode"]:checked') : null;
      const deleteFiles = Boolean(checked && checked.value === "files");
      closeLibClearModal();
      await executeLibClear(deleteFiles);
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
  if ($("btn-lib-toggle-all")) {
    $("btn-lib-toggle-all").addEventListener("click", toggleAllLibraryGroups);
  }
  if ($("lib-view-modes")) {
    $("lib-view-modes").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-lib-view]");
      if (!btn) return;
      const next = btn.dataset.libView === "grid" ? "grid" : "list";
      if (next === state.libView) return;
      state.libView = next;
      state.settings.library_view = next;
      if (api() && api().save_settings) api().save_settings({ library_view: next });
      renderLibraryShelf();
    });
  }
  if ($("btn-lib-add")) {
    $("btn-lib-add").addEventListener("click", () => openLibraryAddMenu($("btn-lib-add")));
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
      const pick = e.target.closest("[data-lib-pick]");
      if (pick) {
        closeLibraryMenu();
        const id = pick.dataset.libPick;
        selectedWorkFiles.set(pick.dataset.libWork, id);
        renderLibraryShelf();
        const card = document.querySelector(`.lib-card[data-lib-id="${CSS.escape(id)}"]`);
        card?.querySelector("[data-lib-pick][aria-pressed=\"true\"]")?.focus({ preventScroll: true });
        return;
      }
      const toggleBtn = e.target.closest("[data-lib-toggle-author]");
      if (toggleBtn) {
        const author = toggleBtn.dataset.libToggleAuthor || t("lib.unknownAuthor");
        // Без перерисовки: CSS плавно сворачивает группу (grid-template-rows 1fr → 0fr)
        const collapsedNow = !state.collapsedLibAuthors.has(author);
        if (collapsedNow) state.collapsedLibAuthors.add(author);
        else state.collapsedLibAuthors.delete(author);
        const groupEl = toggleBtn.closest(".lib-author-group");
        if (groupEl) groupEl.classList.toggle("is-collapsed", collapsedNow);
        toggleBtn.setAttribute("aria-expanded", String(!collapsedNow));
        syncLibCollapseAll();
        return;
      }
      const actBtn = e.target.closest("[data-lib-action]");
      const card = e.target.closest(".lib-card[data-lib-id]");
      if (!actBtn || !card) return;
      const entryId = card.dataset.libId;
      const action = actBtn.dataset.libAction;
      if (action === "menu") {
        openLibraryMenu(entryId, actBtn);
      } else if (action === "open") {
        await openLibraryBook(entryId);
      } else if (action === "resume") {
        if (isActiveBookProcessing()) {
          showToast(t("lib.busySwitchToast"), "info");
          return;
        }
        const opened = await openLibraryBook(entryId);
        if (opened && opened.ok) {
          if (state.activeId) await handleRunClick({ targetId: state.activeId });
        }
      } else if (action === "return") {
        await returnToProcessing();
      } else if (action === "compare") {
        const entry = state.library.find(x => x.id === entryId);
        const peers = state.library.filter(x => entry?.work_candidate_ids?.includes(x.id));
        if (!entry || !peers.length) return;
        const peerId = await confirmWorkLink(entry, peers, state.library);
        if (!peerId) return;
        try {
          const result = await api().link_library_works(entryId, peerId);
          if (!result?.ok) throw new Error(result?.message || workLabels().failed);
          state.library = result.library;
          renderLibraryShelf();
        } catch (err) {
          showToast(err.message || workLabels().failed, "warn");
        }
      } else if (action === "fix-conflict") {
        openLibOrderModal("passports");
      }
    });
    // Правый клик по карточке открывает то же меню у курсора
    $("lib-grid").addEventListener("contextmenu", (e) => {
      const card = e.target.closest(".lib-card[data-lib-id]");
      if (!card) return;
      e.preventDefault();
      openLibraryMenu(card.dataset.libId, null, { x: e.clientX, y: e.clientY });
    });
  }
  // Закрытие меню «три точки»: клик вне, Esc (в фазе захвата, чтобы не закрыть заодно модалки), прокрутка, ресайз
  document.addEventListener("mousedown", (e) => {
    if (libMenuEl && !e.target.closest(".lib-menu") && !e.target.closest('[data-lib-action="menu"]') && !e.target.closest("#btn-lib-add")) {
      closeLibraryMenu();
    }
  });
  document.addEventListener(
    "keydown",
    (e) => {
      if (e.key === "Escape" && libMenuEl) {
        e.stopPropagation();
        const anchor = libMenuAnchor;
        closeLibraryMenu();
        if (anchor && anchor.isConnected) anchor.focus({ preventScroll: true });
      }
    },
    true
  );
  window.addEventListener("resize", closeLibraryMenu);
  document.addEventListener("scroll", closeLibraryMenu, true);
  $("btn-open-guide").addEventListener("click", () => openGuideModal("modes"));
  $("btn-open-settings").addEventListener("click", () => openSettingsModal("providers"));
  $("btn-alert-settings").addEventListener("click", () => openSettingsModal("providers"));
  $("btn-alert-close").addEventListener("click", hideAlert);
  $("btn-alert-more").addEventListener("click", () => {
    const details = $("alert-details");
    const open = details.classList.toggle("hidden") === false;
    $("btn-alert-more").setAttribute("aria-expanded", String(open));
    $("btn-alert-more").textContent = t(open ? "ai.banner.less" : "ai.banner.more");
  });
  if ($("btn-alert-retry-ai")) {
    $("btn-alert-retry-ai").addEventListener("click", async () => {
      const ids = String($("btn-alert-retry-ai").dataset.retryIds || "").split(",").filter(Boolean);
      await retryAi(ids, { showToast });
    });
  }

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
  for (const id of ["set-url", "set-key", "set-timeout"]) {
    $(id).addEventListener("input", resetSettingsConnection);
  }
  $("btn-test-conn").addEventListener("click", testSettingsConnection);
  $("btn-refresh-models").addEventListener("click", testSettingsConnection);

  $("btn-toggle-key").addEventListener("click", () => {
    state.keyVisible = !state.keyVisible;
    $("set-key").type = state.keyVisible ? "text" : "password";
    $("btn-toggle-key").textContent = state.keyVisible ? t("set.hide") : t("set.show");
  });
  $("btn-paste-key").addEventListener("click", async () => {
    if (!api()) return;
    const res = await api().read_clipboard_text();
    if (res && res.ok && res.text) {
      $("set-key").value = res.text.replace(/[\r\n]/g, "").trim();
      resetSettingsConnection();
      showToast(t("set.keyPasted"), "ok");
    } else {
      showToast(t("set.clipboardEmpty"), "warn");
    }
  });

  $("btn-toggle-custom-tasks").addEventListener("click", () => {
    // Плавное раскрытие (grid-template-rows 0fr → 1fr); inert не пускает табуляцию в свёрнутый блок
    const box = $("sidebar-custom-tasks");
    const open = box.classList.toggle("is-open");
    box.inert = !open;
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
    if (!res || !res.ok) showToast((res && res.message) || t("set.logsOpenFail"), "warn");
  });
  $("btn-copy-sysinfo").addEventListener("click", async () => {
    if (!api()) return;
    const res = await api().get_system_info();
    if (res && res.ok) copyPlainText(res.text);
  });
  if ($("btn-diag-integrity")) {
    $("btn-diag-integrity").addEventListener("click", () => {
      closeSettingsModal();
      openLibOrderModal("integrity");
    });
  }

  $("btn-add-files").addEventListener("click", triggerPickFiles);
  $("btn-add-folder").addEventListener("click", triggerPickFolder);
  // Пустая очередь — это зона добавления: клик по ней открывает выбор файлов.
  $("queue-list").addEventListener("click", (ev) => {
    if (ev.target && ev.target.closest("#queue-empty-add")) triggerPickFiles();
  });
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
  if ($("btn-queue-sort")) $("btn-queue-sort").addEventListener("click", toggleQueueSort);
  if ($("btn-queue-select")) {
    $("btn-queue-select").addEventListener("click", () => {
      state.queueSelectMode = !state.queueSelectMode;
      renderQueue();
    });
  }
  if ($("btn-queue-select-all")) {
    $("btn-queue-select-all").addEventListener("click", () => {
      const selectable = (state.queue || []).filter((x) => x && x.status !== "running");
      const allChecked = selectable.length > 0 && selectable.every((x) => state.checkedQueueIds.has(x.id));
      for (const x of selectable) {
        if (allChecked) state.checkedQueueIds.delete(x.id);
        else state.checkedQueueIds.add(x.id);
      }
      renderQueue();
    });
  }
  if ($("btn-res-retry-save")) {
    $("btn-res-retry-save").addEventListener("click", async () => {
      if (state.running) return;
      const activeQ = state.queue.find((x) => x.id === state.activeId) || state.queue[0];
      if (!activeQ) return;
      await retryItemSave(activeQ.id, $("btn-res-retry-save"));
    });
  }
  if ($("btn-res-retry")) {
    $("btn-res-retry").addEventListener("click", async () => {
      if (state.running) return;
      const activeQ = state.queue.find((x) => x.id === state.activeId) || state.queue[0];
      if (activeQ) await handleRunClick({ targetId: activeQ.id });
    });
  }
  document.querySelectorAll("#parallel-books-seg [data-parallel]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const val = sanitizeParallelBooks(btn.dataset.parallel);
      state.settings.max_parallel_books = val;
      syncParallelBooksUI(val);
      if (api() && api().save_settings) {
        await api().save_settings({ max_parallel_books: val });
      }
    });
  });
  $("btn-res-review").addEventListener("click", () => {
    state.workspaceForceReview = true;
    updateWorkspaceVisibility();
    switchTab("edits");
  });
  $("btn-res-logs").addEventListener("click", async () => {
    if (!api()) return;
    const res = await api().open_logs_folder();
    if (!res || !res.ok) showToast((res && res.message) || t("set.journalOpenFail"), "warn");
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
    if (state.xmlUserEdited || state.queue.some(q => q.unsaved || q.has_checkpoint ||
        q.pending_review_count > 0 || (q.status === "done" && !q.finalized))) {
      $("confirm-clear-msg").textContent = t("clearQ.confirmCount", { count: state.queue.length });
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

  bindFormatControls((fmt, inSettings) => {
    if (!inSettings) return setOutputFormat(fmt, true);
    if (!state.outputDraft) return;
    state.outputDraft.output_format = fmt;
    renderFormatControls();
    setSaveMode(state.outputDraft.save_mode, true);
  });
  if ($("btn-queue-format")) {
    $("btn-queue-format").addEventListener("click", (ev) => pickQueueFormat(ev.currentTarget));
  }

  $("btn-run").addEventListener("click", () => handleRunClick());
  $("btn-stop").addEventListener("click", async () => {
    if (api()) await api().stop_processing();
  });

  // Pre-flight modal
  setConnectionListener((lost) => {
    const banner = $("conn-banner");
    if (banner) banner.classList.toggle("hidden", !lost);
    document.body.classList.toggle("has-conn-banner", lost);
    if (!lost) {
      showToast(t("conn.restoredToast"), "ok");
      retryFailedPreview();
    }
  });
  $("btn-conn-retry").addEventListener("click", async () => {
    const a = api();
    if (a && a.get_initial_state) await a.get_initial_state();
  });
  const closePf = () => { state.preflightOptions = null; $("modal-preflight").classList.add("hidden"); };
  $("btn-close-preflight").addEventListener("click", closePf);
  $("btn-pf-cancel").addEventListener("click", closePf);
  $("btn-pf-settings").addEventListener("click", () => {
    closePf();
    openSettingsModal();
  });
  $("btn-pf-lxml").addEventListener("click", async () => {
    const opts = state.preflightOptions;
    closePf();
    if (api() && opts) {
      await startRunWithSources(opts, true);
    }
  });

  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.code === "KeyF") {
      const activeVisible = !$("workspace-active").classList.contains("hidden");
      const modalOpen = !$("modal-settings").classList.contains("hidden")
        || !$("modal-export-copy").classList.contains("hidden")
        || !$("modal-guide").classList.contains("hidden")
        || !$("modal-preflight").classList.contains("hidden")
        || !$("modal-confirm-clear").classList.contains("hidden")
        || ($("modal-lib-delete") && !$("modal-lib-delete").classList.contains("hidden"))
        || ($("modal-lib-clear") && !$("modal-lib-clear").classList.contains("hidden"));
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
      closeUsageModal();
      closeLibOrderModal();
      closeMetaFixModal();
      closeAuthorsModal();
      closeMetaReview();
      closeBookEdit();
      closePf();
      closeConfirmClear();
      closeLibDeleteModal();
      closeLibClearModal();
    }
  });
  initUsageUi();
  initMetaReviewUi({
    toast: (text, kind) => showToast(text, kind),
    onSettings: (s) => {
      if (s && typeof s === "object") state.settings = { ...state.settings, ...s };
    },
  });
  initBookEditUi({
    toast: (text, kind) => showToast(text, kind),
    writeToFile: () => Boolean(state.settings && state.settings.metadata_write_to_file),
    onLibrary: (lib) => {
      state.library = Array.isArray(lib) ? lib : state.library;
      state.libForceFlip = true;
      renderLibraryShelf();
    },
  });
  const switchLibOrderTab = (tab, opts = {}) => {
    const active = tab === "authors" ? "authors" : (tab === "integrity" ? "integrity" : "passports");
    const modal = $("modal-lib-order");
    if (!modal) return;
    if (active !== "passports") stopMetaFixPoll();
    if (active !== "authors") stopAuthorsPoll();
    if (active !== "integrity") stopIntegrityPoll();
    modal.querySelectorAll("[data-order-tab]").forEach((btn) => {
      const on = btn.dataset.orderTab === active;
      btn.classList.toggle("is-active", on);
      btn.setAttribute("aria-selected", on ? "true" : "false");
    });
    if ($("panel-order-passports")) $("panel-order-passports").classList.toggle("hidden", active !== "passports");
    if ($("panel-order-authors")) $("panel-order-authors").classList.toggle("hidden", active !== "authors");
    if ($("panel-order-integrity")) $("panel-order-integrity").classList.toggle("hidden", active !== "integrity");
    if (active === "authors") loadAuthorsTab(opts);
    else if (active === "integrity") openIntegrityTab();
    else startMetaFixTab(opts);
  };
  const openLibOrderModal = (tab = "passports", opts = {}) => {
    const modal = $("modal-lib-order");
    if (!modal) return;
    modal.classList.remove("hidden");
    switchLibOrderTab(tab, opts);
  };
  const closeLibOrderModal = () => {
    const modal = $("modal-lib-order");
    if (modal) modal.classList.add("hidden");
    stopMetaFixPoll();
    stopAuthorsPoll();
    stopIntegrityPoll();
  };
  window.__openLibOrderModal = openLibOrderModal;
  if ($("btn-close-lib-order")) $("btn-close-lib-order").addEventListener("click", closeLibOrderModal);
  if ($("modal-lib-order")) {
    $("modal-lib-order").addEventListener("click", (e) => {
      if (e.target === $("modal-lib-order")) closeLibOrderModal();
      const tabBtn = e.target.closest("[data-order-tab]");
      if (tabBtn && !tabBtn.disabled) {
        switchLibOrderTab(tabBtn.dataset.orderTab);
      }
    });
  }
  if ($("btn-lib-order")) {
    $("btn-lib-order").addEventListener("click", () => {
      const items = Array.isArray(state.library) ? state.library : [];
      const suspectN = countSuspectBooks(items);
      const dupN = Number(state.authorSuggestions || 0);
      openLibOrderModal(suspectN > 0 || dupN === 0 ? "passports" : "authors", { wizard: suspectN > 0 && dupN > 0 });
    });
  }

  initAuthorsUi({
    toast: (text, kind) => showToast(text, kind),
    onLibrary: (lib) => {
      state.library = Array.isArray(lib) ? lib : state.library;
      state.libForceFlip = true;
      renderLibraryShelf();
    },
    onOpenTab: (tab, opts) => openLibOrderModal(tab, opts),
  });
  initBatchPassportUi({
    toast: (text, kind) => showToast(text, kind),
    onApplied: (res) => {
      if (Array.isArray(res.queue)) {
        state.queue = res.queue;
        renderQueue();
      }
      if (Array.isArray(res.library)) {
        state.library = res.library;
        renderLibraryShelf();
      }
      syncActiveBookHeader();
    },
    onFinalized: (res) => applyFinalizeAllResult(res),
  });
  initMetaFixUi({
    toast: (text, kind) => showToast(text, kind),
    onLibrary: (lib) => {
      state.library = Array.isArray(lib) ? lib : state.library;
      state.libForceFlip = true;
      renderLibraryShelf();
    },
    onOpenAuthors: (opts) => openLibOrderModal("authors", opts),
    onOpenTab: (tab, opts) => openLibOrderModal(tab, opts),
  });
  initIntegrityUi({
    toast: (text, kind) => showToast(text, kind),
  });
  initRecoveryUi({
    toast: (text, kind) => showToast(text, kind),
    onLibrary: (lib) => {
      state.library = Array.isArray(lib) ? lib : state.library;
      renderLibraryShelf();
    },
  });
  if ($("btn-lib-tidy")) {
    $("btn-lib-tidy").addEventListener("click", () => {
      const items = Array.isArray(state.library) ? state.library : [];
      const suspectN = countSuspectBooks(items);
      const dupN = Number(state.authorSuggestions || 0);
      if (suspectN > 0) openLibOrderModal("passports", { wizard: dupN > 0 });
      else if (dupN > 0) openLibOrderModal("authors");
    });
  }
  if ($("btn-lib-tidy-dismiss")) {
    $("btn-lib-tidy-dismiss").addEventListener("click", () => {
      state.tidyBannerDismissed = true;
      if ($("lib-tidy-banner")) $("lib-tidy-banner").classList.add("hidden");
    });
  }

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
    const text = entries.map((e) => e.detail ? `${e.tag}: ${e.text}\n  ${t("log.detailTag")} ${e.detail}` : `${e.tag}: ${e.text}`).join("\n");
    if (!text) {
      showToast(t("log.emptyCopy"), "info");
      return;
    }
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        throw new Error("no clipboard");
      }
      showToast(t("log.copiedToast"), "ok");
    } catch (_e) {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try {
        document.execCommand("copy");
        showToast(t("log.copiedToast"), "ok");
      } catch (_e2) {
        showToast(t("log.copyFail"), "warn");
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
      showToast(t("reader.metaAppliedToast"), "ok");
    }
  });

  const handleSaveResult = (res, idNow) => {
    if (res && res.ok) {
      if (res.preview) applyPreviewPayload(res.preview);
      if (res.metadata && res.metadata.applied && res.preview) {
        // Название и автор поменялись в файле — карточка очереди показывает новые
        const q = state.queue.find((x) => x.id === idNow);
        if (q) {
          q.book_title = res.preview.book_title || q.book_title;
          q.book_author = res.preview.book_author || "";
          if (res.preview.book_author_display) q.book_author_display = res.preview.book_author_display;
          renderQueue();
        }
      }
      if (Array.isArray(res.library)) {
        state.library = res.library;
        renderLibraryShelf();
      } else {
        refreshLibraryQuiet();
      }
      showToast(res.message || t("rev.savedShort"), "ok", {
        label: t("rev.openFolder"),
        onClick: () => api() && api().open_item_folder(idNow),
      });
    } else if (res && Array.isArray(res.native_skipped) && res.native_skipped.length && api() && api().revert_unmappable_edits) {
      const firstReason = res.native_skipped[0].reason_text || res.message || t("rev.saveShortFail");
      showToast(firstReason, "warn", {
        label: t("rev.revertUnmappableBtn"),
        onClick: async () => {
          const revRes = await api().revert_unmappable_edits(idNow);
          if (revRes && revRes.ok && revRes.preview) {
            applyPreviewPayload(revRes.preview);
            showToast(t("rev.revertUnmappableOk"), "ok");
          } else if (revRes && revRes.message) {
            showToast(revRes.message, "warn");
          }
        },
      });
    } else {
      showToast((res && res.message) || t("rev.saveShortFail"), "warn");
    }
  };

  // Только кнопка «Сохранить»: перед записью сервер говорит, нужна ли проверка названия/автора.
  // Окно метаданных никогда не открывается само — только из этого обработчика.
  let saveBookBusy = false;
  // Спорные правки перед сохранением: «Принять оставшиеся и сохранить» / «Сохранить без них» / «Отмена».
  const resolvePendingBeforeSave = async (idNow) => {
    const pv = state.activePreview && state.activePreview.id === idNow ? state.activePreview : null;
    const pending = pv ? ((pv.edits || []).filter((c) => c && c.decision === "pending").length
      || Number(pv.pending_review_count || 0)) : 0;
    if (pending < 1) return true;
    const choice = await askPendingBeforeSave($("btn-save-book"), pending);
    if (!choice) return false;
    const res = api().resolve_pending_edits ? await api().resolve_pending_edits(idNow, choice) : null;
    if (!res || !res.ok) {
      showToast((res && res.message) || t("rev.pendingResolveFail"), "warn");
      return false;
    }
    if (res.preview) applyPreviewPayload(res.preview);
    if (Array.isArray(res.library)) state.library = res.library;
    return true;
  };
  // opts.forceMeta — плашка паспорта: окно «Данные книги» показывается даже для подтверждённой книги.
  const saveBookWithReview = async (opts) => {
    if (!api() || !state.activeId || saveBookBusy) return;
    const forceMeta = Boolean(opts && opts.forceMeta === true);
    saveBookBusy = true;
    try {
      const idNow = state.activeId;
      if (!(await flushXmlBeforeSave(idNow))) return;
      if (!(await resolvePendingBeforeSave(idNow))) return;
      const reviewOn = forceMeta || !(state.settings && state.settings.metadata_review_on_save === "off");
      if (!reviewOn || !api().get_metadata_proposal) {
        handleSaveResult(await api().save_item_edits(idNow, null, state.saveMode), idNow);
        return;
      }
      const prop = await api().get_metadata_proposal(idNow, forceMeta);
      if (!prop || !prop.ok) {
        showToast((prop && prop.message) || t("rev.prepareSaveFail"), "warn");
        return;
      }
      if (!prop.needs_review) {
        handleSaveResult(await api().save_item_edits(idNow, null, state.saveMode), idNow);
        return;
      }
      const choice = await openMetaReview(idNow, prop, { saveMode: state.saveMode });
      if (choice.action === "confirmed") {
        handleSaveResult(choice.res, idNow);
      } else if (choice.action === "plain") {
        handleSaveResult(await api().save_item_edits(idNow, null, state.saveMode, choice.token), idNow);
      } else if (choice.action === "stale") {
        showToast(choice.message || t("rev.metaChangedRetry"), "warn");
      }
      // cancel: ничего не сохраняем
    } finally {
      saveBookBusy = false;
    }
  };

  const saveCurrent = async () => {
    if (!api() || !state.activeId) return;
    const idNow = state.activeId;
    if (!(await flushXmlBeforeSave(idNow))) return;
    const res = await api().save_item_edits(idNow, null, state.saveMode);
    handleSaveResult(res, idNow);
  };
  const editActiveBookPassport = async () => {
    if (!api() || !state.activeId || saveBookBusy) return;
    if (!api().get_metadata_proposal) return;
    saveBookBusy = true;
    try {
      const idNow = state.activeId;
      const prop = await api().get_metadata_proposal(idNow, true);
      if (!prop || !prop.ok || !prop.needs_review) {
        showToast((prop && prop.message) || t("rev.prepareSaveFail"), "warn");
        return;
      }
      const choice = await openMetaReview(idNow, prop, { mode: "edit" });
      if (choice.action === "edited" && choice.res) {
        const res = choice.res;
        if (res.preview) applyPreviewPayload(res.preview);
        if (Array.isArray(res.queue)) {
          state.queue = res.queue;
          renderQueue();
        }
        if (Array.isArray(res.library)) {
          state.library = res.library;
          renderLibraryShelf();
        }
        syncActiveBookHeader();
        if (res.message) showToast(res.message, "ok");
      }
    } finally {
      saveBookBusy = false;
    }
  };
  $("btn-save-book").addEventListener("click", saveBookWithReview);
  // Плашка паспорта: режим «только правка» (обновляет паспорт и ставит verified, без финализации).
  if ($("btn-passport-chip")) {
    $("btn-passport-chip").addEventListener("click", editActiveBookPassport);
  }
  // Итог «Сохранить все готовые». Книги с неподтверждённым паспортом не пропускаются молча:
  // открывается «Паспорт пачки», после «Подтвердить и сохранить» они сохраняются (needs_passport).
  const applyFinalizeAllResult = (res) => {
    if (!res.ok) {
      showToast(res.message || t("rev.saveShortFail"), "error");
      return;
    }
    if (Array.isArray(res.queue)) {
      state.queue = res.queue;
      renderQueue();
    }
    if (res.preview && res.preview.id === state.activeId) applyPreviewPayload(res.preview);
    if (Array.isArray(res.library)) {
      state.library = res.library;
      renderLibraryShelf();
    }
    const saved = Number(res.saved || 0);
    const passports = Array.isArray(res.needs_passport) ? res.needs_passport : [];
    // спорные правки текста по-прежнему сохраняются только по одной
    const skipped = Math.max(0, Number(res.needs_review || 0) - passports.length);
    if (Number(res.failed || 0) > 0) {
      const failed = (res.results || []).filter(r => r.code === "save_failed");
      const details = failed.map(r => [r.title, r.message || t("rev.saveShortFail")].filter(Boolean).join(" — "));
      const summary = [t("sidebar.saveAllDone", { n: saved }), t("sidebar.saveAllFailed", { n: res.failed })];
      showToast([...summary, ...details].join("\n"), "error", failed.length ? {
        label: t("res.retry"), onClick: () => saveReadyBooks(failed.map(r => r.item_id)),
      } : null);
    } else if (skipped > 0) {
      showToast(t("sidebar.saveAllSkipped", { saved, skipped }), saved > 0 ? "ok" : "info");
    } else if (saved > 0) {
      showToast(t("sidebar.saveAllDone", { n: saved }), "ok");
    } else if (!passports.length) {
      showToast(t("sidebar.saveAllNothing"), "info");
    }
    syncActiveBookHeader();
    if (passports.length) openBatchPassportConfirm(passports);
  };
  let saveAllBusy = false;
  async function saveReadyBooks(retryIds = null) {
    if (!api()?.finalize_all_ready || saveAllBusy) return;
    const ids = readyToSaveIds().filter(id => !retryIds || retryIds.includes(id));
    if (!ids.length) return showToast(t("sidebar.saveAllNothing"), "info");
    saveAllBusy = true;
    $("btn-save-all-ready").disabled = true;
    try {
      if (state.activeId && !(await flushXmlBeforeSave(state.activeId))) return;
      const res = await api().finalize_all_ready(state.saveMode, ids);
      applyFinalizeAllResult(res || {});
    } finally {
      saveAllBusy = false;
      $("btn-save-all-ready").disabled = false;
    }
  }
  $("btn-save-all-ready")?.addEventListener("click", () => saveReadyBooks());
  // «Принять уверенные и сохранить…»: сводка и итог показывает окно batchreview.js.
  initBatchReview({
    toast: showToast,
    beforeRun: async () => !state.activeId || (await flushXmlBeforeSave(state.activeId)),
    onResult: (res) => {
      if (Array.isArray(res.queue)) {
        state.queue = res.queue;
        renderQueue();
      }
      if (res.preview && res.preview.id === state.activeId) applyPreviewPayload(res.preview);
      if (Array.isArray(res.library)) {
        state.library = res.library;
        renderLibraryShelf();
      }
      syncActiveBookHeader();
      const passports = Array.isArray(res.needs_passport) ? res.needs_passport : [];
      if (passports.length) openBatchPassportConfirm(passports);
    },
  });
  // «Режим проверки»: полноэкранный поток спорных правок (reviewmode.js).
  const resume = $("btn-lib-review");
  resume?.addEventListener("click", async () => {
    if (!api() || resume.disabled) return;
    resume.disabled = true;
    const ids = libraryReviewEntries().map(e => e.id);
    try {
      if (state.activeId && !(await flushXmlBeforeSave(state.activeId))) return;
      const res = await api().resume_library_review(ids);
      if (!res?.ok) {
        showToast(res?.message || t("lib.openFail"), "warn");
        return;
      }
      if (res.failed) showToast(t("rvm.loadFailed", { n: res.failed }), "warn");
      if (!res.item_ids.length) {
        if (!res.failed) showToast(t("rvm.nothing"), "info");
        await refreshLibraryQuiet();
        return;
      }
      state.queue = res.queue;
      state.activeId = res.active_id;
      state.libraryOpen = false;
      state.workspaceForceReview = true;
      state.lastRunResult = null;
      state.collapsedChapters.clear();
      state.editsVisibleLimit = 50;
      renderQueue();
      switchTab("edits");
      updateWorkspaceVisibility();
      updateRunButtonLabel();
      const selected = new Set(res.item_ids);
      await openReviewMode(state.queue.filter(q => selected.has(q.id)));
    } catch {
      showToast(t("lib.openFail"), "warn");
    } finally {
      resume.disabled = false;
    }
  });
  initReviewMode({
    toast: showToast,
    renderQueue,
    restoreActive: async (id, info) => {
      if (id && api() && api().select_item) {
        const pv = await api().select_item(id);
        if (pv && pv.ok !== false) applyPreviewPayload(pv);
      }
      requestAnimationFrame(() => {
        const feed = $("edits-feed");
        const ql = $("queue-list");
        if (feed && info) feed.scrollTop = info.feedScroll;
        if (ql && info) ql.scrollTop = info.queueScroll;
      });
    },
    saveReady: () => { const b = $("btn-save-all-ready"); if (b && !b.disabled) b.click(); },
  });
  $("btn-xml-save").addEventListener("click", saveCurrent);
  $("btn-open-folder").addEventListener("click", async () => {
    if (api() && state.activeId) await api().open_item_folder(state.activeId);
  });
  $("btn-xml-revert").addEventListener("click", async () => {
    if (!api() || !state.activeId) return;
    const res = await api().revert_item_edits(state.activeId);
    if (res && res.ok) {
      applyPreviewPayload(res);
      showToast(t("xml.revertedToast"), "info");
    }
  });

  // Управление режимом «Книга (До / После)» и живое редактирование абзацев
  document.querySelectorAll("#book-view-modes .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => setBookMode(btn.dataset.bookMode));
  });
  document.querySelectorAll("#book-scope-modes .seg-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const sc = btn.dataset.bookScope;
      if (sc === "all" && state.activePreview && state.activePreview.compare_is_light && !isActiveBookProcessing() && api() && state.activeId) {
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
        if (isActiveBookProcessing()) {
          showToast(t("proc.fullTextLaterToast"), "info");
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
      if (!target || isActiveBookProcessing() || !api() || !state.activeId) return;
      const pIdx = Number(target.dataset.pIdx);
      const orig = target.dataset.origEditText ?? "";
      const nextTxt = (target.innerText || "").replace(/\s+/g, " ").trim();
      if (!nextTxt || nextTxt === orig) return;
      const res = await api().edit_paragraph(state.activeId, pIdx, nextTxt);
      if (res && res.ok && !res.unchanged) {
        applyPreviewPayload(res);
        refreshLibraryQuiet();
        showToast(t("reader.paraAppliedToast"), "ok");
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
    syncActiveBookHeader();
    syncXmlHighlight();
    if (state.xmlDebounce) clearTimeout(state.xmlDebounce);
    const id = state.activeId;
    state.xmlDebounce = setTimeout(() => flushXmlBeforeSave(id, true), 180);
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
    $("hero-drop-title").textContent = active ? t("hero.titleDrop") : t("hero.title");
    // Окно целиком — зона сброса: полноэкранная подсветка везде, кроме пустого приветствия (там своя зона)
    const hasBooks = state.queue.length > 0 || Boolean(state.activePreview)
      || (Array.isArray(state.library) && state.library.length > 0);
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

  let activeUploadBatchId = "";
  window.addEventListener("fb2-upload-start", (ev) => {
    const d = (ev && ev.detail) || {};
    activeUploadBatchId = startImportBatch(`upload_pick_${Date.now()}`, {
      phase: "uploading",
      total: d.total || null,
    });
  });
  window.addEventListener("fb2-upload-end", () => {
    if (activeUploadBatchId) {
      finishImportBatch(activeUploadBatchId, null);
      activeUploadBatchId = "";
    }
  });

  initSplitter();
}

export let uiInitialized = false;

export function initUiOnce() {
  if (uiInitialized) return;
  uiInitialized = true;
  initLangFromStorage();
  applyDomTranslations(document);
  syncUiLangControl(getLang());
  bindEvents();
  const langGroup = $("set-ui-lang");
  if (langGroup) {
    langGroup.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-ui-lang]");
      if (!btn || !btn.dataset.uiLang) return;
      setUiLanguage(btn.dataset.uiLang, true);
    });
  }
  updateSearchUI();
  updateEditFilterCounts([]);
  renderLogs();
  setXmlMode("split");
  setBookMode("compare");
  setBookScope("all");
  setProofreadMode(state.settings.proofread_mode || "smart", false);
  renderFormatControls();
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

export function rerenderForLanguage() {
  applyDomTranslations(document);
  syncUiLangControl(getLang());
  renderHeaderAiStatus();
  renderModelSwitcher();
  renderFormatControls();
  setSaveMode(state.saveMode || (state.settings && state.settings.save_mode) || "library", false);
  updateLibraryDirLabels();
  applyPreset(state.preset || "fast", false);
  syncTaskControlsUI();
  renderQueue();
  renderLibraryShelf();
  if (state.activePreview) {
    applyPreviewPayload(state.activePreview);
  } else {
    renderEditsFeed();
    renderLogs();
  }
  if (state.running) {
    tickRunClock();
    renderProcTelemetry();
    if (state.procView === "live") renderProcLivePreview();
  }
  const resWs = $("workspace-result");
  if (resWs && !resWs.classList.contains("hidden")) {
    renderResultScreen();
  }
  syncActiveBookHeader();
  updateTabIndicator(true);
  rerenderSettingsIfOpen();
  rerenderUpdateIfOpen();
  rerenderUsageIfOpen();
  rerenderAuthorsIfOpen();
  rerenderMetaFixIfOpen();
  rerenderIntegrityIfOpen();
  rerenderMetaReviewIfOpen();
  rerenderBookEditIfOpen();
}

export async function setUiLanguage(lang, persist = true) {
  const next = setLang(lang);
  if (state.settings) state.settings.ui_lang = next;
  if (!$("modal-settings").classList.contains("hidden")) resetSettingsConnection();
  rerenderForLanguage();
  if (persist && api() && api().save_settings) {
    try {
      const res = await api().save_settings({ ui_lang: next });
      if (res && res.ok) {
        if (res.settings) state.settings = res.settings;
        if (Array.isArray(res.provider_defs) && res.provider_defs.length) state.providerDefs = res.provider_defs;
        if (Array.isArray(res.output_formats) && res.output_formats.length) state.outputFormats = res.output_formats;
        if (res.connection) state.connection = res.connection;
        rerenderForLanguage();
        refreshCostEstimate();
      }
    } catch (_e) { /* offline / test env */ }
  }
  return next;
}

export let backendConnected = false;

export async function bootstrap() {
  initUiOnce();
  if (backendConnected || !api()) return;
  backendConnected = true;

  const init = await api().get_initial_state();
  state.settings = init.settings || state.settings;
  if (state.settings && state.settings.ui_lang && state.settings.ui_lang !== getLang()) {
    setLang(state.settings.ui_lang);
    applyDomTranslations(document);
    syncUiLangControl(getLang());
  }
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
  state.canPickExportFolder = Boolean(init.can_pick_export_folder);
  state.libView = state.settings.library_view === "grid" ? "grid" : "list";
  state.queueSort = state.settings.queue_sort === "added" ? "added" : "auto";
  if (Array.isArray(state.settings.queue_collapsed_groups)) state.queueCollapsed = new Set(state.settings.queue_collapsed_groups);
  state.activeId = init.active_id || null;
  if (Array.isArray(init.output_formats) && init.output_formats.length) state.outputFormats = init.output_formats;

  renderFormatControls();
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

  await autoConnectOnStartup();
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
  setUiLanguage,
  getLang,
  appendQueueItems,
  patchQueueItemMeta,
  startImportBatch,
  updateImportBatch,
  finishImportBatch,
  renderImportIndicator,
  state,
};
