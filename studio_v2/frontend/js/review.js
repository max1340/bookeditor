/* Модуль review.js — выделен из прежнего app.js без изменения поведения (no build step). */
"use strict";

import { $, MAX_LOG_ENTRIES, SVG_ALERT, SVG_CHECK_SM, SVG_CHEVRON, SVG_X_SM, SVG_X_XS, state } from "./state.js";
import { icon } from "./icons.js";
import { withSourceChoices } from "./sourcechoices.js";
import { queueStatusHtml } from "./status.js";
import { cancelRetryAi, isAiRetryable, retryAi, retryableAiItems } from "./aioutcome.js";
import { classifyLogLine, computeBookInitials, coverTone, typoCoverInner, uncheckNewlyDone, escapeHtml, formatFileSize, isPlaceholderAuthor, normalizeAuthorDisplay, normalizeAuthorField, normalizeAuthorParts } from "./utils.js";
import { t, tp } from "./i18n.js";
import { queueGroup, groupQueueItems, sortQueueItems } from "./queueprogress.js";
import { api } from "./api.js";
import { availableFormats, formatLabel, formatMenuItems, itemFormat, openFormatMenu } from "./formats.js";
import { cancelScheduledRenders, switchProcessingViewToItem, syncPreviewStepper, syncRunControls, trimLogBuffers } from "./progress.js";
import { getActiveBookStats, handleRunClick, refreshCostEstimate, renderBookStatsModal } from "./settings.js";
import { flushXmlBeforeSave, refreshLibraryQuiet, retryItemSave, returnToProcessing, showToast, syncActiveBookHeader, updateRunButtonLabel, updateWorkspaceVisibility } from "./main.js";

export function isActiveBookProcessing() {
  if (!state.running || !state.activeId) return false;
  const activeQ = state.queue.find((x) => x.id === state.activeId);
  if (activeQ) return activeQ.status === "running";
  return state.activeId === state.runItemId;
}

export function updateTabIndicator() {
  const isSub = state.activeTab === "xml" || state.activeTab === "log";
  if ($("review-main-nav")) $("review-main-nav").classList.toggle("hidden", isSub);
  if ($("subview-back-bar")) $("subview-back-bar").classList.toggle("hidden", !isSub);
  if ($("subview-title") && isSub) {
    $("subview-title").textContent = state.activeTab === "xml" ? t("rev.subviewXml") : t("rev.subviewLog");
  }
}

export function highlightXml(xml) {
  const esc = escapeHtml(xml);
  return esc
    .replace(/(&lt;\?[\s\S]*?\?&gt;)/g, '<span class="tok-decl">$1</span>')
    .replace(/(&lt;!--[\s\S]*?--&gt;)/g, '<span class="tok-cmt">$1</span>')
    .replace(/(&lt;\/?[a-zA-Z0-9_:-]+)([\s\S]*?)(\/?&gt;)/g, (_m, open, attrs, close) => {
      const hiAttrs = attrs.replace(
        /([a-zA-Z0-9_:-]+)(=)(&quot;[\s\S]*?&quot;)/g,
        '<span class="tok-attr">$1</span>$2<span class="tok-str">$3</span>'
      );
      return `<span class="tok-tag">${open}</span>${hiAttrs}<span class="tok-tag">${close}</span>`;
    });
}

// A6: признак загрузки превью выбранной книги (для текста пустой ленты правок).
let selectInFlight = false;
// Последняя неудачная загрузка превью: {id, message}. Без неё лента навсегда
// оставалась в «Правки загружаются…», если запрос не прошёл (например, нет связи).
let selectError = null;

// Связь восстановилась — повторяем неудавшуюся загрузку превью активной книги.
export function retryFailedPreview() {
  if (selectError && api() && state.activeId === selectError.id) loadItemPreview(selectError.id);
}

async function loadItemPreview(id) {
  selectInFlight = true;
  selectError = null;
  renderEditsFeed();
  let payload = null;
  try {
    payload = await api().select_item(id);
  } catch (_e) {
    payload = null;
  } finally {
    selectInFlight = false;
  }
  if (state.activeId !== id) return;
  if (payload && payload.ok) {
    applyPreviewPayload(payload);
  } else {
    selectError = { id, message: (payload && payload.message) || t("rev.loadErrDefault") };
    renderEditsFeed();
  }
}
// F9: во время обработки прокручиваем к активной карточке только при смене активной книги.
let lastAutoScrolledQueueId = null;

function scrollActiveQueueCardIntoView(list) {
  if (!state.running || !state.activeId || state.activeId === lastAutoScrolledQueueId) return;
  lastAutoScrolledQueueId = state.activeId;
  const cards = list.querySelectorAll(".q-card");
  for (const card of cards) {
    if (card.dataset.id === state.activeId) {
      if (typeof card.scrollIntoView === "function") card.scrollIntoView({ block: "nearest" });
      break;
    }
  }
}

// Маленькая метка формата вместо цветных «монограмм»; настоящая обложка — только если она есть.
function queueThumbHtml(it) {
  if (it.cover_url) {
    return `<img class="book-cover-thumb" src="${escapeHtml(it.cover_url)}" alt="">`;
  }
  const initials = computeBookInitials(it.book_title, it.book_author, it.name);
  return `<span class="typo-cover is-mini" data-tone="${coverTone(it.book_title, it.name)}">${typoCoverInner({ title: it.book_title || it.name, author: it.book_author, initials })}</span>`;
}

// Метка «→ EPUB» у книги очереди: формат результата. Пока книга не обработана — кнопка, открывающая меню выбора.
function languageOptions() {
  return [
    { id: "", label: t("sidebar.languageAuto") },
    { id: "ru", label: t("sidebar.languageRu") },
    { id: "en", label: t("sidebar.languageEn") },
    { id: "generic", label: t("sidebar.languageGeneric") },
  ];
}

// Определённый язык книги: код (RU/EN/UK…) или "" — если определить не удалось.
function detectedLangCode(it) {
  let code = String(it.language || "").split(/[-_]/)[0].toLowerCase();
  if (!code || code === "und" || code === "auto") code = it.language_override ? "" : String(it.language_profile || "").toLowerCase();
  return code === "generic" || code === "und" ? "" : code;
}

function detectedLangName(it) {
  const code = detectedLangCode(it);
  if (!code) return "—";
  if (code === "ru") return t("sidebar.languageRu");
  if (code === "en") return t("sidebar.languageEn");
  return code.toUpperCase();
}

// Чип языка: всегда код (RU/EN/…) либо одинаковый «—»; при ручном выборе — выбранный профиль.
function profileLabel(it) {
  const override = String(it.language_override || "");
  if (override === "generic") return t("sidebar.languageBasic");
  if (override) return override.toUpperCase();
  return detectedLangCode(it).toUpperCase() || "—";
}

function queueLanguageChipHtml(it) {
  const option = languageOptions().find(opt => opt.id === (it.language_profile || ""));
  const title = escapeHtml(t("sidebar.language", {
    language: (it.language || "—").toUpperCase(),
    profile: option ? option.label : profileLabel(it),
  }));
  const label = escapeHtml(profileLabel(it));
  if (it.status === "running" || it.in_current_run) return `<span class="q-fmt-chip is-static" title="${title}">${label}</span>`;
  return `<button class="q-fmt-chip${it.language_override ? " is-custom" : ""}" type="button" data-q-language="${escapeHtml(it.id)}" aria-haspopup="menu" aria-expanded="false" aria-label="${title}" title="${title}">${label}</button>`;
}

function queueFormatChipHtml(it) {
  if (availableFormats().length < 2) return "";
  const fmt = itemFormat(it);
  // Нативный режим — только EPUB → EPUB; у ещё не обработанной книги считаем сразу по текущим настройкам,
  // чтобы подпись менялась при смене глобального формата без ожидания ответа сервера.
  const pending = it.status !== "done" && it.status !== "running";
  const srcEpub = /\.epub$/i.test(String(it.path || it.name || ""));
  const native = fmt === "epub" && (pending
    ? srcEpub
    : it.pipeline_mode === "native_epub");
  // Подпись везде одинаковая: «→ формат результата». Нативный режим виден только в подсказке.
  const label = `→ ${formatLabel(fmt)}`;
  const nativeTitle = native ? t("queue.nativeEpub") : "";
  const locked = it.status === "running" || it.status === "done";
  if (locked) return `<span class="q-fmt-chip is-static" title="${escapeHtml(nativeTitle || t("sidebar.formatStaticTitle"))}">${escapeHtml(label)}</span>`;
  const custom = Boolean(it.output_format);
  return `<button class="q-fmt-chip${custom ? " is-custom" : ""}" type="button" data-q-format="${escapeHtml(it.id)}" aria-haspopup="menu" aria-expanded="false" title="${escapeHtml(nativeTitle || (custom ? t("sidebar.formatCustomTitle") : t("sidebar.formatDefaultTitle")))}">${escapeHtml(label)}</button>`;
}

async function pickItemFormat(anchorEl, itemId) {
  const it = state.queue.find((x) => x.id === itemId);
  if (!it || !api() || !api().set_item_output_format) return;
  openFormatMenu(anchorEl, formatMenuItems(String(it.output_format || "")), async (choice) => {
    const res = await api().set_item_output_format(itemId, choice);
    if (res && res.ok === false && res.message) showToast(res.message, "warn");
    if (res && Array.isArray(res.queue)) state.queue = res.queue;
    renderQueue();
  }, t("sidebar.formatForBook"));
}

function renderQueueSkeletonHtml(count = 2) {
  return Array.from({ length: count }, () => `
    <div class="q-card-skeleton" aria-hidden="true">
      <div class="q-skel-cover"></div>
      <div class="q-skel-lines">
        <div class="q-skel-line"></div>
        <div class="q-skel-line is-short"></div>
      </div>
    </div>`).join("");
}

/** Компактный значок ↻ «Повторить с ИИ» в строке статуса (без рамки-контейнера, высота строки не меняется). */
function aiRetryChipHtml(it) {
  if (it.status === "running" || !isAiRetryable(it)) return "";
  if (it.retry_queued) {
    // Книга уже стоит в очереди повторов: компактно «Ожидает» + отмена, без рамки и без скачка высоты.
    const waiting = escapeHtml(t("ai.retry.queued"));
    const cancel = escapeHtml(t("ai.retry.cancel"));
    return `<span class="q-retry-queued" title="${waiting}">${waiting}</span>`
      + `<button class="q-retry-ai is-cancel" type="button" data-retry-ai-cancel="${escapeHtml(it.id)}" title="${cancel}" aria-label="${cancel}">${icon("close", "sm")}</button>`;
  }
  const label = escapeHtml(t("ai.retry.btn"));
  return `<button class="q-retry-ai" type="button" data-retry-ai="${escapeHtml(it.id)}" title="${label}" aria-label="${label}">${icon("retry", "sm")}</button>`;
}

function renderQueueCardHtml(it, { animate = false, enterDelayMs = 0 } = {}) {
  const sel = it.id === state.activeId ? "is-selected" : "";
  const sizeStr = formatFileSize(it.size_bytes);
  const displayTitle = it.book_title || it.name;
  const authorDisplay = normalizeAuthorDisplay(
    it.book_author_display || it.bookAuthorDisplay || it.book_author
  );
  const authorPart = `${authorDisplay} · `;
  const subLine = `${authorPart}${sizeStr || it.encoding || "UTF-8"}`;
  const ckptDone = Number(it.checkpoint_completed || 0);
  const ckptTotal = Number(it.checkpoint_total || 0);
  const ckptMeta = ckptTotal > 0
    ? `<span class="q-ckpt-meta">${escapeHtml(t("rev.ckptBatch", { done: Math.min(ckptDone, ckptTotal), total: ckptTotal }))}</span>`
    : "";
  // A8: у книги с ошибкой причина — главное, а «Продолжить» — вторичная кнопка (логика Resume не меняется).
  const isError = it.status === "error";
  const canRetrySave = isError && Boolean(it.can_retry_save) && it.status !== "running";
  const resumeCls = isError ? "is-secondary" : "is-primary";
  const checkpointHtml = canRetrySave ? `
      <div class="q-ckpt-block">
        <span class="q-ckpt-actions">
          <button class="q-ckpt-btn is-primary" type="button" data-retry-save="${escapeHtml(it.id)}">${escapeHtml(t("rev.retrySaveBtn"))}</button>
        </span>
      </div>` : (it.has_checkpoint && it.status !== "running" && it.status !== "done" ? `

      <div class="q-ckpt-block">
        ${ckptMeta}
        <span class="q-ckpt-actions">
          <button class="q-ckpt-btn ${resumeCls}" type="button" data-ckpt-resume="${escapeHtml(it.id)}">${escapeHtml(t("rev.resumeBtn"))}</button>
          <button class="q-ckpt-btn is-secondary" type="button" data-ckpt-restart="${escapeHtml(it.id)}">${escapeHtml(t("rev.restartBtn"))}</button>
        </span>
      </div>` : "");
  const errorReason = isError
    ? String(it.stage_detail || t("rev.itemFailDefault")).trim()
    : "";
  const errorLineHtml = isError
    ? `<div class="q-error-reason" title="${escapeHtml(errorReason)}">${escapeHtml(errorReason)}</div>`
    : "";
  const enterCls = animate ? " q-card-enter" : "";
  const enterStyle = animate && enterDelayMs > 0 ? ` style="--enter-delay: ${enterDelayMs}ms"` : "";
  return `
    <div class="q-card ${sel}${state.checkedQueueIds.has(it.id) ? "" : " is-unchecked"}${enterCls}" data-id="${escapeHtml(it.id)}"${enterStyle}>

      <div class="q-cover-slot" aria-hidden="true">${queueThumbHtml(it)}</div>
      <div class="q-card-body">
        <div class="q-top">
          <span class="q-name" title="${escapeHtml(it.path || displayTitle)}">${escapeHtml(displayTitle)}</span>
          <button class="q-rm" data-rm="${escapeHtml(it.id)}" type="button" title="${escapeHtml(t("sidebar.removeFromQueueTitle"))}" aria-label="${escapeHtml(t("rev.removeItemAria", { title: displayTitle }))}">${SVG_X_SM}</button>
          <input class="q-check" type="checkbox" data-q-check="${escapeHtml(it.id)}" ${state.checkedQueueIds.has(it.id) ? "checked" : ""} ${it.status === "running" ? "disabled" : ""} aria-label="${escapeHtml(t("sidebar.chooseOneBook"))}" title="${escapeHtml(t("sidebar.chooseOneBook"))}">
        </div>
        ${errorLineHtml}
        <div class="q-sub-line">
          <span class="q-author-line" title="${escapeHtml(subLine)}">${escapeHtml(subLine)}</span>
          ${queueFormatChipHtml(it)}
          ${queueLanguageChipHtml(it)}
          <span class="q-meta-row">${queueStatusHtml(it)}${aiRetryChipHtml(it)}</span>
        </div>
      </div>
      ${checkpointHtml}
    </div>
  `;
}

function bindQueueCardEvents(scopeEl, list) {
  scopeEl.querySelectorAll(".q-check").forEach((chk) => {
    chk.addEventListener("click", (ev) => ev.stopPropagation());
    chk.addEventListener("change", (ev) => {
      ev.stopPropagation();
      const id = chk.dataset.qCheck;
      if (!id) return;
      if (chk.checked) state.checkedQueueIds.add(id);
      else state.checkedQueueIds.delete(id);
      const cardEl = chk.closest(".q-card");
      if (cardEl) cardEl.classList.toggle("is-unchecked", !chk.checked);
      const selAllBtnNow = $("btn-queue-select-all");
      if (selAllBtnNow) {
        const selectable = state.queue.filter((x) => x && x.status !== "running");
        const allChecked = selectable.length > 0 && selectable.every((x) => state.checkedQueueIds.has(x.id));
        selAllBtnNow.textContent = allChecked ? t("sidebar.deselectAll") : t("sidebar.selectAll");
      }
      syncRunControls();
      updateRunButtonLabel();
      refreshCostEstimate();
    });
  });

  scopeEl.querySelectorAll("[data-q-language]").forEach((btn) => {
    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const it = state.queue.find(q => q.id === btn.dataset.qLanguage);
      if (!it) return;
      const options = languageOptions().map(opt => ({
        ...opt,
        label: !opt.id ? t("sidebar.languageAutoDetected", { profile: detectedLangName(it) }) : opt.label,
        current: opt.id === (it.language_override || ""),
      }));
      openFormatMenu(btn, options, async (choice) => {
        const res = await api().set_item_language(it.id, choice);
        if (res && !res.ok && res.message) showToast(res.message, "warn");
        if (res && Array.isArray(res.queue)) state.queue = res.queue;
        renderQueue();
      }, t("sidebar.languageMenu"));
    });
  });

  scopeEl.querySelectorAll("[data-q-format]").forEach((btn) => {
    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      pickItemFormat(btn, btn.dataset.qFormat);
    });
  });

  scopeEl.querySelectorAll(".q-card").forEach((card) => {
    card.addEventListener("click", async (ev) => {
      if (ev.target && ev.target.closest(".q-check, .q-rm, .q-ckpt-btn, .q-ckpt-resume, .q-ckpt-restart, .q-fmt-chip")) return;
      const id = card.dataset.id;
      if (id && api()) {
        state.libraryOpen = false;
        const switched = state.activeId !== id;
        if (switched && state.xmlUserEdited && !(await flushXmlBeforeSave())) return;
        if (switched) {
          state.collapsedChapters.clear();
          state.expandedChapters.clear();
          state.expandedTypes.clear();
          state.expandedTypeGroups.clear();
          state.editsVisibleLimit = 50;
          const _clickedForReview = state.queue.find((x) => x.id === id);
          state.workspaceForceReview = Boolean(_clickedForReview && _clickedForReview.status === "done");
          state.lastRunResult = null;
        }
        state.activeId = id;
        if (switched) {
          const clickedItem = state.queue.find((x) => x.id === id);
          if (state.running && clickedItem && clickedItem.status === "running") {
            switchProcessingViewToItem(id);
            renderQueue();
            updateWorkspaceVisibility();
            return;
          }
          clearPreview(true);
        }
        renderQueue();
        await loadItemPreview(id);
      }
    });
  });
  scopeEl.querySelectorAll(".q-rm").forEach((btn) => {
    btn.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      if (!api()) return;
      if (state.xmlUserEdited && !(await flushXmlBeforeSave())) return;
      const res = await api().remove_item(btn.dataset.rm);
      if (res.ok) {
        state.lastRunResult = null;
        state.workspaceForceReview = false;
        state.queue = res.queue || [];
        state.activeId = res.active_id || null;
        renderQueue();
        if (res.preview && res.preview.ok) applyPreviewPayload(res.preview);
        else clearPreview();
      } else if (res.message) {
        showToast(res.message, "warn");
      }
    });
  });
  scopeEl.querySelectorAll("[data-retry-ai]").forEach((btn) => {
    btn.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      await retryAi([btn.dataset.retryAi], { showToast });
    });
  });
  scopeEl.querySelectorAll("[data-retry-ai-cancel]").forEach((btn) => {
    btn.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      await cancelRetryAi([btn.dataset.retryAiCancel]);
      renderQueue();
    });
  });
  scopeEl.querySelectorAll("[data-retry-ai-all]").forEach((btn) => {
    btn.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      await retryAi(null, { showToast });
    });
  });
  scopeEl.querySelectorAll("[data-retry-save]").forEach((btn) => {
    btn.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      await retryItemSave(btn.dataset.retrySave, btn);
    });
  });
  scopeEl.querySelectorAll("[data-ckpt-resume]").forEach((btn) => {
    btn.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      if (state.running) return;
      await handleRunClick({ targetId: btn.dataset.ckptResume, action: "resume" });
    });
  });
  scopeEl.querySelectorAll("[data-ckpt-restart]").forEach((btn) => {
    btn.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      if (state.running) return;
      await handleRunClick({ targetId: btn.dataset.ckptRestart, action: "restart" });
    });
  });
}

function syncQueueHeaderControls(list, count) {
  list.classList.toggle("is-selecting", Boolean(state.queueSelectMode));
  const selBtn = $("btn-queue-select");
  const selAllBtn = $("btn-queue-select-all");
  if (selBtn) {
    selBtn.classList.toggle("hidden", count <= 1 && !state.queueSelectMode);
    selBtn.textContent = state.queueSelectMode ? t("sidebar.selectDone") : t("sidebar.select");
    selBtn.setAttribute("aria-pressed", String(Boolean(state.queueSelectMode)));
  }
  if (selAllBtn) {
    selAllBtn.classList.toggle("hidden", !state.queueSelectMode || count === 0);
    const selectable = state.queue.filter((x) => x && x.status !== "running");
    const allChecked = selectable.length > 0 && selectable.every((x) => state.checkedQueueIds.has(x.id));
    selAllBtn.textContent = allChecked ? t("sidebar.deselectAll") : t("sidebar.selectAll");
  }
  const sortBtn = $("btn-queue-sort");
  if (sortBtn) {
    const auto = state.queueSort !== "added";
    sortBtn.classList.toggle("hidden", count <= 1);
    sortBtn.textContent = auto ? t("queue.sortAuto") : t("queue.sortAdded");
    sortBtn.title = auto ? t("queue.sortAutoTitle") : t("queue.sortAddedTitle");
    sortBtn.setAttribute("aria-pressed", String(auto));
  }
  const fmtBtn = $("btn-queue-format");
  if (fmtBtn) {
    fmtBtn.classList.toggle("hidden", !state.queueSelectMode || count === 0 || availableFormats().length < 2);
  }
}

export function appendQueueItems(newItems) {
  if (!Array.isArray(newItems) || !newItems.length) return;
  const list = $("queue-list");
  if (!list) return;
  const prevScrollTop = list.scrollTop;
  // Убираем пустую заглушку или skeleton-карточки перед добавлением реальных книг.
  list.querySelectorAll(".queue-empty, .q-card-skeleton").forEach((el) => el.remove());

  const existingIds = new Set(Array.from(list.querySelectorAll(".q-card")).map((el) => el.dataset.id));
  const toInsert = [];
  for (const it of newItems) {
    if (!it || !it.id || existingIds.has(it.id)) continue;
    existingIds.add(it.id);
    if (!state.knownQueueIds.has(it.id)) {
      state.knownQueueIds.add(it.id);
      if (it.status !== "done") state.checkedQueueIds.add(it.id);
    }
    toInsert.push(it);
  }
  if (!toInsert.length) return;
  if (state.queueSort !== "added") {
    // Автопорядок: новая книга «в очереди» должна встать выше готовых — проще перерисовать весь список.
    const tail = Array.from(list.querySelectorAll(".q-card")).pop();
    const tailItem = tail ? state.queue.find((x) => x && x.id === tail.dataset.id) : null;
    if (tailItem && tailItem.status === "done") {
      renderQueue();
      return;
    }
  }

  const tpl = document.createElement("template");
  tpl.innerHTML = toInsert
    .map((it, idx) => renderQueueCardHtml(it, { animate: true, enterDelayMs: idx < 8 ? idx * 20 : 0 }))
    .join("");
  const frag = tpl.content;
  bindQueueCardEvents(frag, list);
  list.appendChild(frag);
  list.scrollTop = prevScrollTop;

  const count = state.queue.length;
  $("queue-count").textContent = tp("plural.files", count);
  syncQueueHeaderControls(list, count);
  syncRunControls();
  updateRunButtonLabel();
  updateWorkspaceVisibility();
  refreshCostEstimate();
}

export function patchQueueItemMeta(ev) {
  if (!ev || !ev.item_id) return;
  const list = $("queue-list");
  if (!list) return;
  const card = list.querySelector(`.q-card[data-id="${CSS.escape(String(ev.item_id))}"]`);
  if (!card) return;
  const it = state.queue.find((x) => x && x.id === ev.item_id);
  if (ev.cover_url) {
    const slot = card.querySelector(".q-cover-slot");
    if (slot) {
      slot.innerHTML = `<img class="book-cover-thumb is-meta-loaded" src="${escapeHtml(ev.cover_url)}" alt="">`;
    }
  }
  if (it) {
    const displayTitle = it.book_title || it.name;
    const nameEl = card.querySelector(".q-name");
    if (nameEl && nameEl.textContent !== displayTitle) nameEl.textContent = displayTitle;
    const authorEl = card.querySelector(".q-author-line");
    if (authorEl) {
      const sizeStr = formatFileSize(it.size_bytes);
      const authorDisplay = normalizeAuthorDisplay(
        it.book_author_display || it.bookAuthorDisplay || it.book_author
      );
      const subLine = `${authorDisplay} · ${sizeStr || it.encoding || "UTF-8"}`;
      authorEl.textContent = subLine;
      authorEl.title = subLine;
    }
  }
}

/** Положения карточек до перерисовки — для плавного перемещения при пересортировке (FLIP). */
function captureQueueRects(list) {
  const rects = new Map();
  list.querySelectorAll(".q-card").forEach((card) => {
    rects.set(card.dataset.id, card.getBoundingClientRect().top);
  });
  return rects;
}

function flipQueueCards(list, before) {
  if (!before || !before.size) return;
  if (typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const moved = [];
  list.querySelectorAll(".q-card").forEach((card) => {
    const prev = before.get(card.dataset.id);
    if (prev == null) return;
    const delta = prev - card.getBoundingClientRect().top;
    if (Math.abs(delta) > 1) moved.push([card, delta]);
  });
  if (!moved.length || moved.length > 60) return;
  moved.forEach(([card, delta]) => {
    card.style.transition = "none";
    card.style.transform = `translateY(${delta}px)`;
  });
  requestAnimationFrame(() => {
    moved.forEach(([card]) => {
      card.style.transition = "transform var(--dur-2) var(--ease-out)";
      card.style.transform = "";
      card.addEventListener("transitionend", () => { card.style.transition = ""; }, { once: true });
    });
  });
}

/** Переключатель порядка очереди «Авто / Как добавлено»; выбор хранится в настройках интерфейса. */
export function toggleQueueSort() {
  state.queueSort = state.queueSort === "added" ? "auto" : "added";
  if (state.settings) state.settings.queue_sort = state.queueSort;
  if (api() && api().save_settings) api().save_settings({ queue_sort: state.queueSort });
  renderQueue();
}

export function renderQueue() {
  const queueIds = new Set(state.queue.map((x) => x.id));
  for (const id of Array.from(state.checkedQueueIds)) {
    if (!queueIds.has(id)) state.checkedQueueIds.delete(id);
  }
  for (const id of Array.from(state.knownQueueIds)) {
    if (!queueIds.has(id)) state.knownQueueIds.delete(id);
  }
  for (const it of state.queue) {
    if (!it || !it.id) continue;
    if (!state.knownQueueIds.has(it.id)) {
      state.knownQueueIds.add(it.id);
      if (it.status !== "done") state.checkedQueueIds.add(it.id);
    }
  }

  uncheckNewlyDone(state.queue, state.prevQueueStatuses, state.checkedQueueIds);

  updateWorkspaceVisibility();
  updateRunButtonLabel();
  syncActiveBookHeader();
  refreshCostEstimate();
  const list = $("queue-list");
  const count = state.queue.length;

  $("queue-count").textContent = tp("plural.files", count);
  syncRunControls();

  const prevScrollTop = list.scrollTop;
  const prevRects = captureQueueRects(list);
  syncQueueHeaderControls(list, count);

  if (!count) {
    state.queueSelectMode = false;
    list.classList.remove("is-selecting");
    syncQueueHeaderControls(list, 0);
    const importing = state.importBatches && state.importBatches.size > 0;
    list.innerHTML = importing
      ? renderQueueSkeletonHtml(2)
      : `<button id="queue-empty-add" class="queue-empty" type="button">${escapeHtml(t("sidebar.queueEmpty"))}</button>`;
    return;
  }

  const retryable = retryableAiItems();
  const retryAllHtml = retryable.length > 1
    ? `<div class="q-retry-all"><button class="q-ckpt-btn is-secondary" type="button" data-retry-ai-all>${escapeHtml(t("ai.retry.all", { n: retryable.length }))}</button></div>`
    : "";
  const ordered = sortQueueItems(state.queue, state.queueSort);
  let cardsHtml;
  if (state.queueSort === "added") {
    cardsHtml = ordered.map((it) => renderQueueCardHtml(it)).join("");
  } else {
    // Группы с компактными заголовками; пустые не показываем, свёрнутые не рисуют карточки.
    cardsHtml = groupQueueItems(ordered).map((g) => {
      const open = !state.queueCollapsed.has(g.key);
      const label = t(`queue.group.${g.key}`);
      return `<button class="q-group-head" type="button" data-q-group="${g.key}" aria-expanded="${open}" title="${escapeHtml(t("queue.groupToggle"))}">${SVG_CHEVRON}<span class="q-group-name">${escapeHtml(label)}</span><span class="q-group-count tabular">${g.items.length}</span></button>`
        + (open ? g.items.map((it) => renderQueueCardHtml(it)).join("") : "");
    }).join("");
  }
  list.innerHTML = retryAllHtml + cardsHtml;

  list.scrollTop = prevScrollTop;
  flipQueueCards(list, prevRects);
  scrollActiveQueueCardIntoView(list);
  bindQueueCardEvents(list, list);
  list.querySelectorAll("[data-q-group]").forEach((head) => {
    head.addEventListener("click", () => toggleQueueGroup(head.dataset.qGroup));
  });
}

function saveQueueCollapsed() {
  const arr = Array.from(state.queueCollapsed);
  if (state.settings) state.settings.queue_collapsed_groups = arr;
  if (api() && api().save_settings) api().save_settings({ queue_collapsed_groups: arr });
}

export function toggleQueueGroup(key) {
  if (state.queueCollapsed.has(key)) state.queueCollapsed.delete(key);
  else state.queueCollapsed.add(key);
  saveQueueCollapsed();
  renderQueue();
}

if (typeof document !== "undefined" && document.addEventListener) {
  // Поповер хода запуска просит показать книгу, спрятанную в свёрнутой группе.
  document.addEventListener("queue-reveal", () => {
    if (!state.queueCollapsed.size) return;
    state.queueCollapsed.clear();
    saveQueueCollapsed();
    renderQueue();
  });
}

export function clearPreview(isLoading = false) {
  cancelScheduledRenders();
  state.activePreview = null;
  state.collapsedChapters.clear();
  state.editsVisibleLimit = 50;
  state.logLines = [];
  state.logEntries = [];
  state.xmlDirty = false;
  state.xmlUserEdited = false;
  state.logDirty = false;
  if (typeof _xmlWrapMirror !== "undefined" && _xmlWrapMirror) {
    _xmlWrapMirror.innerHTML = "";
  }
  updateWorkspaceVisibility();
  syncActiveBookHeader();
  $("tab-edits-badge").textContent = "0";
  updateEditFilterCounts([]);
  if ($("edits-toolbar")) $("edits-toolbar").classList.add("hidden");
  $("edits-group-bar").classList.add("hidden");
  $("edits-feed").innerHTML = isLoading
    ? `
    <div class="edits-feed-inner">
      <div class="empty-state">
        <h3>${escapeHtml(t("rev.openingTitle"))}</h3>
        <p>${escapeHtml(t("rev.openingDesc"))}</p>
      </div>
    </div>`
    : `
    <div class="edits-feed-inner">
      <div class="empty-state">
        <h3>${escapeHtml(t("rev.emptyRunTitle"))}</h3>
        <p>${escapeHtml(t("rev.emptyRunDesc"))}</p>
      </div>
    </div>`;
  $("book-reader-content").innerHTML = isLoading
    ? `<div class="empty-state"><h3>${escapeHtml(t("rev.openingTitle"))}</h3><p>${escapeHtml(t("rev.openingDesc"))}</p></div>`
    : `<div class="empty-state"><h3>${escapeHtml(t("rev.noBookSelected"))}</h3><p>${escapeHtml(t("rev.noBookReaderDesc"))}</p></div>`;
  $("book-compare-grid").innerHTML = isLoading
    ? `<div class="empty-state cmp-empty-state"><h3>${escapeHtml(t("rev.openingTitle"))}</h3><p>${escapeHtml(t("rev.openingDesc"))}</p></div>`
    : `<div class="empty-state cmp-empty-state"><h3>${escapeHtml(t("rev.noBookSelected"))}</h3><p>${escapeHtml(t("reader.noBookCompare"))}</p></div>`;
  $("tab-book-badge").textContent = "0";
  $("book-change-counter").textContent = t("rev.editsCounterZero");
  if ($("meta-summary-line")) $("meta-summary-line").textContent = t("reader.aboutBook");
  state.activeChangePos = -1;
  invalidateChangeRowsCache();
  $("xml-editor").value = "";
  $("xml-highlight").innerHTML = "";
  $("xml-gutter").textContent = "1";
  $("xml-right-book").innerHTML = "";
  $("xml-right-diff").innerHTML = "";
  $("xml-valid-badge").className = "xml-badge";
  $("xml-valid-badge").textContent = t("xml.idle");
  const dot = $("tab-xml-dot");
  dot.className = "xml-valid-dot";
  dot.textContent = "·";
  dot.title = t("rev.menuXmlDotTitle");
  $("xml-diff-counts").textContent = "";
  $("meta-title").value = "";
  $("meta-first").value = "";
  $("meta-last").value = "";
  renderLogs();
}

// Вкладка 1: Понятные карточки «Было → Стало», фильтры со счётчиками и главы

export const KIND_LABELS = {
  get heading() { return t("rev.kindHeading"); },
  get ocr() { return t("rev.kindOcr"); },
  get link() { return t("rev.kindLink"); },
  get metadata() { return t("rev.kindMetadata"); },
  get structure() { return t("rev.kindStructure"); },
  get typography() { return t("rev.kindTypography"); },
  get proofread() { return t("rev.kindProofread"); },
  get manual() { return t("rev.kindManual"); },
  get edit() { return t("rev.kindEdit"); },
};

export function updateEditFilterCounts(cards) {
  const list = cards || [];
  const counts = { all: list.length, review: 0, epubSkipped: 0 };
  let acceptAllN = 0;
  let unacceptedConf = 0;
  for (const c of list) {
    const k = c.kind || "edit";
    counts[k] = (counts[k] || 0) + 1;
    if (c.decision === "pending") counts.review += 1;
    if (c.native_skipped) counts.epubSkipped += 1;
    if (c.decision !== "accepted" && c.revertible !== false) acceptAllN += 1;
    if (c.confidence === "confident" && c.decision !== "accepted" && c.revertible !== false) unacceptedConf += 1;
  }
  if (state.editFilter === "epubSkipped" && !counts.epubSkipped) state.editFilter = "all";
  const revPill = $("pill-filter-review");
  if (revPill) {
    revPill.classList.toggle("hidden", counts.review === 0);
    const rc = $("review-cnt-pill");
    if (rc) rc.textContent = String(counts.review);
  }
  document.querySelectorAll("#edit-filters .filter-pill").forEach((pill) => {
    const kind = pill.dataset.kind;
    pill.classList.toggle("is-active", kind === (state.editFilter || "all"));
    pill.setAttribute("aria-pressed", String(kind === (state.editFilter || "all")));
    const cnt = counts[kind] || 0;
    const badge = pill.querySelector(".fp-cnt");
    if (badge) badge.textContent = String(cnt);
    pill.classList.toggle("is-zero", kind !== "all" && kind !== "review" && cnt === 0);
  });
  updateAcceptAllButton(list, acceptAllN);
  const accConfBtn = $("btn-accept-confident");
  if (accConfBtn) {
    const hasPendingRev = counts.review > 0;
    accConfBtn.classList.toggle("hidden", !unacceptedConf && !hasPendingRev);
    accConfBtn.disabled = unacceptedConf === 0;
    accConfBtn.title = unacceptedConf > 0
      ? t("rev.acceptConfidentCount", { count: unacceptedConf })
      : t("rev.acceptConfidentDone");
  }
}

export function updateSearchUI() {
  const val = ($("edit-search").value || "").length > 0;
  $("edit-search-kbd").classList.toggle("hidden", val);
  $("btn-clear-search").classList.toggle("hidden", !val);
}

function pendingCountFromPreview(pv) {
  if (!pv) return 0;
  if (pv.pending_review_count != null) return Math.max(0, Number(pv.pending_review_count || 0));
  return ((pv.edits || []).filter((c) => c && c.decision === "pending")).length;
}

function recomputePreviewPending(pv) {
  if (!pv) return 0;
  const n = ((pv.edits || []).filter((c) => c && c.decision === "pending")).length;
  pv.pending_review_count = n;
  return n;
}

function updateQueueCardReviewCount(it, pending) {
  const list = $("queue-list");
  if (!list) return false;
  let card = null;
  for (const c of list.querySelectorAll(".q-card")) {
    if (c.dataset && c.dataset.id === it.id) { card = c; break; }
  }
  if (!card) return false;
  const metaRow = card.querySelector(".q-meta-row");
  if (!metaRow) return false;
  metaRow.innerHTML = queueStatusHtml(it, pending) + aiRetryChipHtml(it);
  return true;
}

function syncActiveQueueReviewCount(pv = null) {
  const src = pv || state.activePreview;
  if (!src || !state.queue || !state.queue.length) return;
  const id = src.id || state.activeId;
  const idx = state.queue.findIndex((x) => x && x.id === id);
  if (idx < 0) return;
  const pending = pendingCountFromPreview(src);
  const it = state.queue[idx];
  const editsTotal = Array.isArray(src.edits) ? src.edits.length : Number(it.edits_total || 0);
  const oldGroup = queueGroup(it);
  const fileChanged = typeof src.finalized === "boolean" &&
    (it.finalized !== src.finalized || it.unsaved !== Boolean(src.unsaved));
  if (fileChanged) {
    it.finalized = src.finalized;
    it.unsaved = Boolean(src.unsaved);
  }
  if (fileChanged || Number(it.pending_review_count || 0) !== pending || Number(it.edits_total || 0) !== editsTotal) {
    it.pending_review_count = pending;
    it.edits_total = editsTotal;
    if ((state.queueSort !== "added" && oldGroup !== queueGroup(it)) || !updateQueueCardReviewCount(it, pending)) renderQueue();
  }
  syncActiveBookHeader();
}

function isLibraryShelfVisible() {
  const hero = $("workspace-empty-hero");
  return Boolean(hero && !hero.classList.contains("hidden"));
}

function applyLibraryFromResponse(res) {
  if (res && Array.isArray(res.library)) {
    state.library = res.library;
    if (isLibraryShelfVisible()) {
      state.libraryDirty = false;
      renderLibraryShelf();
    } else {
      state.libraryDirty = true;
    }
  } else {
    refreshLibraryQuiet();
  }
}

function undoToastAction(itemId, prev) {
  if (!prev || typeof prev !== "object" || !Object.keys(prev).length) return undefined;
  return {
    label: t("rev.undo"),
    onClick: async () => {
      const r = await api().restore_decisions_batch(itemId, prev);
      applyUndoResult(itemId, prev, r);
    },
  };
}

export async function handleEditDecision(editId, decision) {
  if (!api() || !state.activeId || !editId) return;
  if (isActiveBookProcessing()) {
    showToast(t("rev.waitBookFinish"), "info");
    return;
  }
  const feed = $("edits-feed");
  const prevScroll = feed ? feed.scrollTop : 0;
  const itemId = state.activeId;
  const res = await api().accept_edits_batch(itemId, [editId], decision);
  if (state.activeId !== itemId) return;
  if (res && res.ok) {
    if (decision === "rejected" && Number(res.skipped_non_revertible || 0) > 0) {
      showToast(t("rev.irreversibleEdit"), "warn");
      return;
    }
    if (!res.updated) return;
    applyLocalDecisions([editId], decision);
    state.bookCompareDirty = true;
    recomputePreviewPending(state.activePreview);
    renderEditsFeed();
    if (feed) feed.scrollTop = prevScroll;
    syncActiveQueueReviewCount();
    applyLibraryFromResponse(res);
    const toastMsg = decision === "rejected" ? t("rev.editRejectedToast") : t("rev.editAcceptedToast");
    showToast(toastMsg, "ok", undoToastAction(itemId, res.prev_decisions));
  } else if (res && res.message) {
    showToast(res.message, "warn");
  }
}

export async function handleBulkDecision(editIds, decision, label = "") {
  if (!api() || !state.activeId || !editIds || !editIds.length) return;
  if (isActiveBookProcessing()) {
    showToast(t("rev.waitBookFinish"), "info");
    return;
  }
  const feed = $("edits-feed");
  const prevScroll = feed ? feed.scrollTop : 0;
  const itemId = state.activeId;
  const res = await api().set_edits_decision_bulk(itemId, editIds, decision);
  if (state.activeId !== itemId) return;
  if (res && res.ok) {
    if (res.preview && res.preview.ok) {
      applyPreviewPayload(res.preview);
      if (feed) feed.scrollTop = prevScroll;
    }
    applyLibraryFromResponse(res);
    const updated = Number(res.updated || 0);
    if (!updated) {
      showToast(t("rev.allAlreadyAccepted"), "info");
      return;
    }
    const word = decision === "rejected" ? t("rev.groupRejectedWord") : t("rev.groupAcceptedWord");
    showToast(`${word}${label ? ` (${label})` : ""}: ${updated}`, "ok", undoToastAction(itemId, res.prev_decisions));
  } else if (res && res.message) {
    showToast(res.message, "warn");
  }
}

export async function handleFastBatch(ids) {
  if (!api() || !state.activeId || isActiveBookProcessing() || !ids.length) return;
  const itemId = state.activeId;
  const res = await api().accept_edits_batch(itemId, ids, "accepted");
  if (!res || !res.ok) return;
  const prev = res.prev_decisions || {};
  const count = Object.keys(prev).length;
  if (!count) {
    showToast(t("rev.allAlreadyAccepted"), "info");
    return;
  }
  requestAnimationFrame(() => {
    if (state.activeId !== itemId) return;
    applyLocalDecisions(Object.keys(prev), "accepted");
    state.bookCompareDirty = true;
    recomputePreviewPending(state.activePreview);
    renderEditsFeed();
    syncActiveQueueReviewCount();
  });
  applyLibraryFromResponse(res);
  showToast(t("rev.acceptedCountUndo", { count }), "ok", undoToastAction(itemId, prev));
}

export async function handleAcceptConfident() {
  if (!api() || !state.activeId || isActiveBookProcessing()) return;
  const feed = $("edits-feed");
  const prevScroll = feed ? feed.scrollTop : 0;
  const itemId = state.activeId;
  const res = await api().accept_confident_edits(itemId);
  if (state.activeId !== itemId) return;
  if (res && res.ok) {
    if (res.preview && res.preview.ok) {
      applyPreviewPayload(res.preview);
      if (feed) feed.scrollTop = prevScroll;
    }
    syncActiveQueueReviewCount();
    applyLibraryFromResponse(res);
    const updated = Number(res.updated || 0);
    if (!updated) {
      showToast(t("rev.acceptConfidentDone"), "ok");
      return;
    }
    showToast(t("rev.acceptConfidentToast", { count: updated }), "ok", undoToastAction(itemId, res.prev_decisions));
  }
}

// ---- Принять всё + Undo -------------------------------------------------

export function updateAcceptAllButton(list, precomputedN) {
  const btn = $("btn-accept-all");
  if (!btn) return;
  const n = typeof precomputedN === "number"
    ? precomputedN
    : (list || []).filter((c) => c.decision !== "accepted" && c.revertible !== false).length;
  btn.textContent = n > 0 ? t("rev.acceptAllCount", { count: n }) : t("rev.allAccepted");
  btn.disabled = n === 0;
  // Один стиль с кнопкой группы: активна — primary; «Всё принято» — disabled btn-secondary.
  btn.classList.toggle("btn-primary", n > 0);
  btn.classList.toggle("btn-secondary", n === 0);
}

function applyUndoResult(itemId, prev, result) {
  if (!result || !result.ok) return;
  applyLibraryFromResponse(result);
  const pv = state.activePreview;
  if (!result.updated || state.activeId !== itemId || !pv || pv.id !== itemId) return;
  for (const c of pv.edits || []) {
    if (prev[c.id]) c.decision = prev[c.id];
  }
  pv.unsaved = true;
  pv.saved_current = false;
  state.bookCompareDirty = true;
  recomputePreviewPending(pv);
  renderEditsFeed();
  syncActiveQueueReviewCount();
  syncActiveBookHeader();
}

/**
 * «Сохранить книгу» при оставшихся спорных правках: компактный выбор у кнопки.
 * Возвращает Promise: "accept" | "reject" | null (отмена, Esc или клик мимо).
 */
let pendingChoiceEl = null;
export function askPendingBeforeSave(anchorEl, n) {
  if (pendingChoiceEl) pendingChoiceEl.dispatchEvent(new CustomEvent("pending-choice-close"));
  return new Promise((resolve) => {
    const menu = document.createElement("div");
    menu.className = "lib-menu pending-choice";
    menu.setAttribute("role", "dialog");
    menu.setAttribute("aria-label", t("rev.pendingChoiceTitle", { n }));
    menu.innerHTML = `<div class="lib-menu-info" role="presentation">${escapeHtml(t("rev.pendingChoiceTitle", { n }))}</div>`
      + `<button class="lib-menu-item" type="button" data-pending-pick="accept"><span>${escapeHtml(t("rev.pendingAccept", { n }))}</span></button>`
      + `<button class="lib-menu-item" type="button" data-pending-pick="reject"><span>${escapeHtml(t("rev.pendingReject"))}</span></button>`
      + `<button class="lib-menu-item" type="button" data-pending-pick="cancel"><span>${escapeHtml(t("rev.pendingCancel"))}</span></button>`;
    document.body.appendChild(menu);
    pendingChoiceEl = menu;
    const rect = menu.getBoundingClientRect();
    const a = anchorEl ? anchorEl.getBoundingClientRect() : { left: 16, bottom: 16, top: 16, width: 0 };
    const x = Math.max(8, Math.min(a.left, window.innerWidth - rect.width - 8));
    let y = a.bottom + 4;
    if (y + rect.height > window.innerHeight - 8) y = Math.max(8, a.top - rect.height - 4);
    menu.style.left = `${x}px`;
    menu.style.top = `${y}px`;
    requestAnimationFrame(() => menu.classList.add("is-open"));
    const first = menu.querySelector("[data-pending-pick]");
    if (first) first.focus({ preventScroll: true });
    let done = false;
    const finish = (val) => {
      if (done) return;
      done = true;
      document.removeEventListener("mousedown", onOutside, true);
      document.removeEventListener("keydown", onKey, true);
      if (pendingChoiceEl === menu) pendingChoiceEl = null;
      menu.classList.remove("is-open");
      setTimeout(() => menu.remove(), 140);
      resolve(val);
    };
    const onOutside = (ev) => {
      if (!menu.contains(ev.target) && !(anchorEl && anchorEl.contains(ev.target))) finish(null);
    };
    const onKey = (ev) => { if (ev.key === "Escape") finish(null); };
    document.addEventListener("mousedown", onOutside, true);
    document.addEventListener("keydown", onKey, true);
    menu.addEventListener("pending-choice-close", () => finish(null));
    menu.addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-pending-pick]");
      if (!btn) return;
      const pick = btn.getAttribute("data-pending-pick");
      finish(pick === "accept" || pick === "reject" ? pick : null);
    });
  });
}

/** Текст плашки паспорта: «Автор · Название · Серия №N · Формат». */
export function passportChipText(passport, book = passport) {
  if (!passport) return "";
  const parts = [];
  parts.push(passport.author || t("rev.passportNoAuthor"));
  if (passport.title) parts.push(passport.title);
  if (passport.series) {
    const no = passport.series_no != null && passport.series_no !== "" ? ` ${t("rev.passportSeriesNo", { n: passport.series_no })}` : "";
    parts.push(`${passport.series}${no}`);
  }
  if (passport.format_label) parts.push(passport.format_label);
  if (book.language_profile) parts.push(profileLabel(book));
  return parts.join(" · ");
}

export function applyLocalDecisions(ids, decision) {
  const pv = state.activePreview;
  if (!ids.length || !pv || !pv.edits) return;
  const set = new Set(ids);
  for (const c of pv.edits) {
    if (set.has(c.id)) c.decision = decision;
  }
  // Решение изменилось — файл на диске уже не соответствует экрану: кнопка снова «Сохранить».
  pv.unsaved = true;
  pv.saved_current = false;
  syncActiveBookHeader();
}

export async function handleAcceptAll() {
  if (!api() || !state.activeId || isActiveBookProcessing()) return;
  const itemId = state.activeId;
  const res = await api().accept_all_pending(itemId, state.editFilter || "all", state.editQuery || "");
  if (!res || !res.ok) {
    if (res && res.message) showToast(res.message, "warn");
    return;
  }
  const prev = res.prev_decisions || {};
  const ids = Object.keys(prev);
  requestAnimationFrame(() => {
    if (state.activeId !== itemId) return;
    applyLocalDecisions(ids, "accepted");
    state.bookCompareDirty = true;
    recomputePreviewPending(state.activePreview);
    renderEditsFeed();
    syncActiveQueueReviewCount();
  });
  applyLibraryFromResponse(res);
  if (!ids.length) {
    showToast(t("rev.allAlreadyAccepted"), "ok");
    return;
  }
  showToast(t("rev.acceptedEditsUndo", { edits: tp("plural.edits", ids.length) }), "ok", {
    label: t("rev.undo"),
    onClick: async () => {
      const r = await api().restore_decisions_batch(itemId, prev);
      applyUndoResult(itemId, prev, r);
    },
  });
}

// ---- OTA ----------------------------------------------------------------

function matchesReviewFilter(c, fKind, q) {
  if (fKind === "epubSkipped") {
    if (!c.native_skipped) return false;
  } else if (fKind === "review") {
    if (c.decision !== "pending") return false;
  } else if (fKind !== "all" && c.kind !== fKind) {
    return false;
  }
  if (!q) return true;
  return [c.reason, c.summary, c.before, c.after, c.chapter].join(" ").toLowerCase().includes(q);
}

export async function handleGroupDecision(chapter, decision) {
  if (!api() || !state.activeId || !chapter) return;
  if (isActiveBookProcessing()) {
    showToast(t("rev.waitBookFinish"), "info");
    return;
  }
  const feed = $("edits-feed");
  const prevScroll = feed ? feed.scrollTop : 0;
  const itemId = state.activeId;
  const fKind = state.editFilter || "all";
  const q = (state.editQuery || "").trim().toLowerCase();
  const ids = (state.activePreview?.edits || [])
    .filter((c) => matchesReviewFilter(c, fKind, q))
    .filter((c) => (c.chapter || (c.kind === "metadata" ? t("rev.chapterBookData") : t("rev.chapterNone"))) === chapter)
    .filter((c) => c.id && c.revertible !== false && c.p_idx != null && !c.native_skipped)
    .map((c) => c.id);
  if (!ids.length) return;
  const res = await api().set_edits_decision_bulk(itemId, ids, decision);
  if (state.activeId !== itemId) return;
  if (res && res.ok) {
    if (res.preview && res.preview.ok) {
      applyPreviewPayload(res.preview);
      if (feed) feed.scrollTop = prevScroll;
    }
    applyLibraryFromResponse(res);
    const updated = Number(res.updated || 0);
    if (!updated) {
      showToast(t("rev.allAlreadyAccepted"), "info");
      return;
    }
    const actionWord = decision === "rejected" ? t("rev.groupRejectedWord") : t("rev.groupAcceptedWord");
    const extra = res.skipped_non_revertible ? t("rev.skippedNonRevertible", { count: res.skipped_non_revertible }) : "";
    showToast(t("rev.chapterDecisionToast", { action: actionWord, count: updated, extra }), "ok", undoToastAction(itemId, res.prev_decisions));
  } else if (res && res.message) {
    showToast(res.message, "warn");
  }
}

export function renderEditsSkeletons() {
  return [1, 2, 3].map(() => `
    <div class="skeleton-card" aria-hidden="true">
      <div class="skel-line" style="width: 38%;"></div>
      <div class="skel-row">
        <div class="skel-box"></div>
        <div class="skel-box"></div>
      </div>
    </div>
  `).join("");
}

export function renderEditCardHtml(c) {
  const beforeBody = c.sentence_before_html || c.before_html || escapeHtml(c.sentence_before || c.before);
  const afterBody = c.sentence_after_html || c.after_html || escapeHtml(c.sentence_after || c.after);
  const isRejected = c.decision === "rejected";
  const isPending = c.decision === "pending";
  const canDecide = c.revertible !== false && c.p_idx != null && Boolean(c.id) && !c.native_skipped;
  const disabledTitle = c.native_skipped
    ? ((c.native_skipped.reason_text || c.reason || t("rev.nativeSkippedTitle")))
    : t("rev.structuralDisabledTitle");
  const disabledAttr = canDecide ? "" : `disabled title="${escapeHtml(disabledTitle)}"`;
  const chapterTxt = c.chapter || (c.kind === "metadata" ? t("rev.chapterBookData") : t("rev.chapterBookText"));
  const reasonTxt = (c.native_skipped && c.native_skipped.reason_text) || c.reason || c.summary || t("rev.kindEdit");

  let actionsHtml = "";
  if (c.native_skipped) {
    actionsHtml = "";
  } else if (isRejected) {
    actionsHtml = `<button class="decision-btn is-accept" data-decision="accepted" data-edit-id="${escapeHtml(c.id || "")}" type="button" ${disabledAttr}><span>${escapeHtml(t("rev.revert"))}</span></button>`;
  } else if (isPending) {
    actionsHtml = `
      <button class="decision-btn is-accept" data-decision="accepted" data-edit-id="${escapeHtml(c.id || "")}" type="button" ${disabledAttr}>${SVG_CHECK_SM}<span>${escapeHtml(t("rev.accept"))}</span></button>
      <button class="decision-btn is-reject" data-decision="rejected" data-edit-id="${escapeHtml(c.id || "")}" type="button" ${disabledAttr}>${SVG_X_XS}<span>${escapeHtml(t("rev.reject"))}</span></button>`;
  } else {
    actionsHtml = `<button class="decision-btn is-reject" data-decision="rejected" data-edit-id="${escapeHtml(c.id || "")}" type="button" ${disabledAttr}>${SVG_X_XS}<span>${escapeHtml(t("rev.reject"))}</span></button>`;
  }

  const statusBadge = isPending
    ? `<span class="edit-review-pill">${escapeHtml(t("rev.pending"))}</span>`
    : isRejected
    ? `<span class="edit-rejected-pill">${escapeHtml(t(c.native_skipped ? "rev.nativeSkippedTitle" : "rev.rejected"))}</span>`
    : "";

  const stateCls = isRejected ? "is-rejected" : isPending ? "is-review" : "";
  const jumpAttr = c.search_text ? `data-jump="${escapeHtml(c.search_text)}"` : "";
  const clickCls = c.search_text ? "is-clickable" : "";
  const cardTitle = c.search_text ? `title="${escapeHtml(t("rev.jumpToTextTitle"))}"` : "";

  return `
    <article class="edit-card ${stateCls} ${clickCls}" data-edit-id="${escapeHtml(c.id || "")}" ${jumpAttr} ${cardTitle}>
      <div class="edit-card-head">
        <div class="edit-card-meta">
          <span class="edit-chapter-tag" title="${escapeHtml(chapterTxt)}">${escapeHtml(chapterTxt)}</span>
          ${statusBadge}
          <span class="edit-summary">${escapeHtml(reasonTxt)}</span>
        </div>
        <div class="edit-card-actions">${actionsHtml}</div>
      </div>
      <div class="edit-diff-grid">
        <div class="diff-col is-before">
          <span class="diff-col-lbl">${escapeHtml(t("rev.diffBefore"))}</span>
          <span class="diff-col-txt">${beforeBody || "—"}</span>
        </div>
        <div class="diff-col is-after">
          <span class="diff-col-lbl">${escapeHtml(isRejected ? t("rev.diffRejected") : isPending ? t("rev.diffSuggested") : t("rev.diffAfter"))}</span>
          <span class="diff-col-txt">${afterBody || "—"}</span>
        </div>
      </div>
    </article>`;
}

// Реестр групп type-группировки: id для «Принять все» храним в Map, а не в data-атрибутах.
const editsTypeGroupRegistry = new Map();

// Кэш строк сравнения для навигации по изменениям: пересобирается только после
// перерисовки #book-compare-grid, чтобы стрелки не сканировали весь DOM на каждый клик.
let _changedRowsCache = null;
let _activeChangeRow = null;

function invalidateChangeRowsCache() {
  _changedRowsCache = null;
  _activeChangeRow = null;
}

function editTypeGroupKey(c) {
  return c.decision === "pending"
    ? `pending_${c.group_key || c.kind || "other"}`
    : (c.group_key || c.kind || "other");
}

function getTypeGroupRevertibleIds(gkey) {
  const entry = editsTypeGroupRegistry.get(gkey);
  if (entry) return entry.revertibleIds;
  const edits = (state.activePreview && state.activePreview.edits) || [];
  const ids = [];
  for (const c of edits) {
    if (editTypeGroupKey(c) !== gkey) continue;
    if (c.revertible !== false && c.p_idx != null && c.id) ids.push(c.id);
  }
  return ids;
}

function findEditCardEl(feed, editId) {
  if (!feed || !editId) return null;
  const cards = feed.querySelectorAll(".edit-card[data-edit-id]");
  for (const el of cards) {
    if (el.dataset.editId === editId) return el;
  }
  return null;
}

function ensureEditsFeedDelegation(feed) {
  if (!feed || feed.dataset.delegated === "1") return;
  feed.dataset.delegated = "1";
  feed.addEventListener("click", handleEditsFeedClick);
}

function handleEditsFeedClick(ev) {
  const target = ev.target;
  if (!target || typeof target.closest !== "function") return;
  const feed = ev.currentTarget;

  const errRetrySaveBtn = target.closest(".js-err-retry-save");
  if (errRetrySaveBtn) {
    retryItemSave(errRetrySaveBtn.dataset.retrySave, errRetrySaveBtn);
    return;
  }

  const errLogBtn = target.closest(".js-err-open-log");
  if (errLogBtn) {
    switchTab("log");
    return;
  }

  const resetBtn = target.closest(".js-reset-filters");
  if (resetBtn) {
    state.editFilter = "all";
    state.editQuery = "";
    state.editsVisibleLimit = 50;
    $("edit-search").value = "";
    updateSearchUI();
    document.querySelectorAll("#edit-filters .filter-pill").forEach((p) => {
      p.classList.toggle("is-active", p.dataset.kind === "all");
    });
    renderEditsFeed();
    return;
  }

  const decisionBtn = target.closest("[data-decision][data-edit-id]");
  if (decisionBtn) {
    ev.stopPropagation();
    handleEditDecision(decisionBtn.dataset.editId, decisionBtn.dataset.decision);
    return;
  }

  const groupDecisionBtn = target.closest("[data-group-decision][data-chapter]");
  if (groupDecisionBtn) {
    ev.stopPropagation();
    handleGroupDecision(groupDecisionBtn.dataset.chapter, groupDecisionBtn.dataset.groupDecision);
    return;
  }

  const typeToggle = target.closest(".type-toggle");
  if (typeToggle) {
    const k = typeToggle.dataset.gkey || "";
    const grp = typeToggle.closest(".type-group");
    if (!state.expandedTypes.has(k)) {
      state.expandedTypes.add(k);
      if (grp) grp.classList.remove("is-collapsed");
      typeToggle.setAttribute("aria-expanded", "true");
    } else {
      state.expandedTypes.delete(k);
      if (grp) grp.classList.add("is-collapsed");
      typeToggle.setAttribute("aria-expanded", "false");
    }
    return;
  }

  const toggleExpand = target.closest(".js-toggle-type-expand");
  if (toggleExpand) {
    const k = toggleExpand.dataset.gkey || "";
    const prevTop = feed.scrollTop;
    if (state.expandedTypeGroups.has(k)) state.expandedTypeGroups.delete(k);
    else state.expandedTypeGroups.add(k);
    renderEditsFeed();
    feed.scrollTop = prevTop;
    return;
  }

  const acceptTypeGroup = target.closest(".js-accept-type-group");
  if (acceptTypeGroup) {
    const ids = getTypeGroupRevertibleIds(acceptTypeGroup.dataset.gkey || "");
    handleFastBatch(ids);
    return;
  }

  const chapterToggle = target.closest(".chapter-toggle:not(.type-toggle)");
  if (chapterToggle) {
    const ch = chapterToggle.dataset.chapter || "";
    const grp = chapterToggle.closest(".chapter-group");
    if (!state.expandedChapters.has(ch)) {
      state.expandedChapters.add(ch);
      if (grp) grp.classList.remove("is-collapsed");
      chapterToggle.setAttribute("aria-expanded", "true");
    } else {
      state.expandedChapters.delete(ch);
      if (grp) grp.classList.add("is-collapsed");
      chapterToggle.setAttribute("aria-expanded", "false");
    }
    return;
  }

  const moreEdits = target.closest(".js-more-edits");
  if (moreEdits) {
    const prevTop = feed.scrollTop;
    state.editsVisibleLimit = (Number(state.editsVisibleLimit) || 50) + 50;
    renderEditsFeed();
    feed.scrollTop = prevTop;
    return;
  }

  const allEdits = target.closest(".js-all-edits");
  if (allEdits) {
    const prevTop = feed.scrollTop;
    const total = ((state.activePreview && state.activePreview.edits) || []).length;
    state.editsVisibleLimit = total + 1000;
    renderEditsFeed();
    feed.scrollTop = prevTop;
    return;
  }

  const moreType = target.closest(".js-more-type-edits");
  if (moreType) {
    const prevTop = feed.scrollTop;
    state.editsVisibleLimit = (Number(state.editsVisibleLimit) || 50) + 50;
    renderEditsFeed();
    feed.scrollTop = prevTop;
    return;
  }

  const allType = target.closest(".js-all-type-edits");
  if (allType) {
    const prevTop = feed.scrollTop;
    const gkey = allType.dataset.gkey || "";
    const entry = editsTypeGroupRegistry.get(gkey);
    const total = entry ? entry.cards.length : 0;
    state.editsVisibleLimit = Math.max(Number(state.editsVisibleLimit) || 50, total);
    if (gkey) state.expandedTypeGroups.add(gkey);
    renderEditsFeed();
    feed.scrollTop = prevTop;
    return;
  }

  const card = target.closest(".edit-card[data-jump]");
  if (card) {
    if (target.closest("button")) return;
    const needle = card.dataset.jump || "";
    if (!needle) return;
    switchTab("reader");
    jumpToTextInBook(needle);
  }
}

export function renderEditsFeed() {
  const feed = $("edits-feed");
  const groupBar = $("edits-group-bar");
  const toolbar = $("edits-toolbar");
  const pv = state.activePreview;
  const cards = (pv && pv.edits) ? pv.edits : [];
  const activeQ = state.queue.find((x) => x.id === state.activeId);
  const hasError = (pv && pv.status === "error") || (activeQ && activeQ.status === "error");

  ensureEditsFeedDelegation(feed);
  editsTypeGroupRegistry.clear();

  if (toolbar) toolbar.classList.toggle("hidden", cards.length === 0);
  $("tab-edits-badge").textContent = String(cards.length);
  updateEditFilterCounts(cards);

  if (hasError && !cards.length) {
    groupBar.classList.add("hidden");
    const errMsg = (activeQ && activeQ.stage_detail) || t("rev.errProcessDefault");
    const retrySaveHtml = activeQ && activeQ.can_retry_save
      ? `<button class="btn btn-primary btn-sm js-err-retry-save" type="button" data-retry-save="${escapeHtml(activeQ.id)}">${escapeHtml(t("rev.retrySaveBtn"))}</button>`
      : "";
    feed.innerHTML = `
      <div class="edits-feed-inner">
        <div class="edits-error-box" role="alert">
          ${SVG_ALERT}
          <strong>${escapeHtml(t("rev.errTitle"))}</strong>
          <span>${escapeHtml(errMsg)}</span>
          ${retrySaveHtml}
          <button class="btn btn-secondary btn-sm js-err-open-log" type="button">${escapeHtml(t("res.logs"))}</button>
        </div>
      </div>`;
    return;
  }

  if (!cards.length && state.running && activeQ && activeQ.status === "running") {
    groupBar.classList.add("hidden");
    feed.innerHTML = `<div class="edits-feed-inner">${renderEditsSkeletons()}</div>`;
    return;
  }

  if (!cards.length && state.running && activeQ && activeQ.status === "pending") {
    groupBar.classList.add("hidden");
    const inRun = Boolean(activeQ.in_current_run);
    const pendingHtml = inRun
      ? `<div class="empty-state"><h3>${escapeHtml(t("rev.inQueueTitle"))}</h3><p>${escapeHtml(t("rev.inQueueDesc"))}</p><button class="btn btn-secondary btn-sm js-return-proc" type="button">${escapeHtml(t("rev.returnToRunningBtn"))}</button></div>`
      : `<div class="empty-state"><h3>${escapeHtml(t("rev.notInRunTitle"))}</h3><p>${escapeHtml(t("rev.notInRunDesc"))}</p><div style="display:flex;gap:8px;justify-content:center;flex-wrap:wrap;margin-top:12px;"><button class="btn btn-primary btn-sm js-enqueue-book" type="button" data-enqueue-id="${escapeHtml(activeQ.id)}">${escapeHtml(t("rev.addToRunBtn"))}</button><button class="btn btn-ghost btn-sm js-return-proc" type="button">${escapeHtml(t("rev.returnToRunningBtn"))}</button></div></div>`;
    feed.innerHTML = `<div class="edits-feed-inner">${pendingHtml}</div>`;
    feed.querySelectorAll(".js-return-proc").forEach((btn) => {
      btn.addEventListener("click", () => returnToProcessing());
    });
    const enqBtn = feed.querySelector(".js-enqueue-book");
    if (enqBtn) {
      enqBtn.addEventListener("click", async () => {
        if (!api() || !api().enqueue_items) return;
        enqBtn.disabled = true;
        const res = await withSourceChoices(choices => api().enqueue_items([enqBtn.dataset.enqueueId], choices));
        if (res && res.ok && res.enqueued?.includes(enqBtn.dataset.enqueueId)) {
          activeQ.in_current_run = true;
          showToast(t("rev.addedToRunToast"), "ok");
          renderQueue();
          renderEditsFeed();
        } else {
          enqBtn.disabled = false;
          if (!res?.ok && !res?.cancelled) showToast((res && res.message) || t("rev.addToRunFail"), "warn");
        }
      });
    }
    return;
  }

  if (!cards.length && state.running && !(activeQ && activeQ.status === "done")) {
    groupBar.classList.add("hidden");
    feed.innerHTML = `<div class="edits-feed-inner">${renderEditsSkeletons()}</div>`;
    return;
  }

  if (!cards.length) {
    groupBar.classList.add("hidden");
    // A6: готовая книга без загруженных правок — не «запустите обработку», а честный текст.
    const isDone = Boolean(activeQ && activeQ.status === "done");
    let emptyHtml;
    const failed = !selectInFlight && selectError && activeQ && selectError.id === activeQ.id;
    if (failed) {
      emptyHtml = `<div class="empty-state"><h3>${escapeHtml(t("rev.loadErrTitle"))}</h3><p>${escapeHtml(selectError.message)}</p>`
        + `<button class="btn btn-secondary" type="button" data-retry-preview="${escapeHtml(activeQ.id)}">${escapeHtml(t("res.retry"))}</button></div>`;
    } else if (isDone && (selectInFlight || !pv)) {
      emptyHtml = `<div class="empty-state"><h3>${escapeHtml(t("rev.loading"))}</h3></div>`;
    } else if (isDone) {
      emptyHtml = `<div class="empty-state"><h3>${escapeHtml(t("rev.nothingToFixTitle"))}</h3><p>${escapeHtml(t("rev.nothingToFixDesc"))}</p></div>`;
    } else if (pv) {
      emptyHtml = `<div class="empty-state"><h3>${escapeHtml(t("rev.noEditsYetTitle"))}</h3><p>${escapeHtml(t("rev.noEditsYetDesc"))}</p></div>`;
    } else {
      emptyHtml = `<div class="empty-state"><h3>${escapeHtml(t("rev.emptyRunTitle"))}</h3><p>${escapeHtml(t("rev.emptyWindowDesc"))}</p></div>`;
    }
    feed.innerHTML = `<div class="edits-feed-inner">${emptyHtml}</div>`;
    const retryBtn = feed.querySelector("[data-retry-preview]");
    if (retryBtn) retryBtn.addEventListener("click", () => api() && loadItemPreview(retryBtn.dataset.retryPreview));
    return;
  }

  const fKind = state.editFilter;
  const q = state.editQuery.trim().toLowerCase();
  const filtered = cards.filter((c) => matchesReviewFilter(c, fKind, q));

  updateAcceptAllButton(filtered, filtered.filter(c => c.id && !c.native_skipped && c.decision !== "accepted").length);

  if (!filtered.length) {
    groupBar.classList.add("hidden");
    feed.innerHTML = `
      <div class="edits-feed-inner">
        <div class="empty-state">
          <h3>${escapeHtml(t("rev.noFilterTitle"))}</h3>
          <p>${escapeHtml(t("rev.noFilterDesc"))}</p>
          <button class="btn btn-secondary btn-sm js-reset-filters" type="button">${escapeHtml(t("rev.resetFilters"))}</button>
        </div>
      </div>`;
    return;
  }

  let acceptedTotal = 0;
  let pendingTotal = 0;
  for (const c of filtered) {
    if (c.decision === "accepted") acceptedTotal += 1;
    else if (c.decision === "pending") pendingTotal += 1;
  }
  groupBar.classList.remove("hidden");
  $("edits-summary-text").textContent = pendingTotal > 0
    ? t("rev.summaryAcceptedPending", { acc: acceptedTotal, total: filtered.length, pend: pendingTotal })
    : t("rev.summaryAccepted", { acc: acceptedTotal, total: filtered.length });

  let bodyHtml = "";
  const visibleLimit = Math.max(1, Number(state.editsVisibleLimit) || 50);
  if (state.editsGrouping === "type") {
    const typeMap = new Map();
    for (const c of filtered) {
      const gKey = editTypeGroupKey(c);
      const baseLbl = c.group_label || KIND_LABELS[c.kind] || t("rev.kindOther");
      const gLabel = c.decision === "pending" ? t("rev.groupReviewPrefix", { label: baseLbl }) : baseLbl;
      if (!typeMap.has(gKey)) typeMap.set(gKey, { key: gKey, label: gLabel, hasPending: c.decision === "pending", cards: [] });
      typeMap.get(gKey).cards.push(c);
    }
    const orderedGroups = Array.from(typeMap.values()).sort((a, b) => {
      if (a.hasPending !== b.hasPending) return a.hasPending ? -1 : 1;
      return b.cards.length - a.cards.length;
    });
    bodyHtml = orderedGroups.map((grp) => {
      const isCollapsed = !state.expandedTypes.has(grp.key);
      const isExpandedAll = state.expandedTypeGroups.has(grp.key) || grp.hasPending;
      const shownCards = isExpandedAll ? grp.cards.slice(0, visibleLimit) : grp.cards.slice(0, 3);
      const hiddenCount = grp.cards.length - shownCards.length;
      const revertibleIds = [];
      let needsAcceptCount = 0;
      for (const c of grp.cards) {
        if (c.revertible !== false && c.p_idx != null && c.id && !c.native_skipped) {
          revertibleIds.push(c.id);
          if (c.decision !== "accepted") needsAcceptCount += 1;
        }
      }
      editsTypeGroupRegistry.set(grp.key, { cards: grp.cards, revertibleIds });
      const cardsHtml = shownCards.map(renderEditCardHtml).join("");
      let footHtml = "";
      if (isExpandedAll) {
        const footBtns = [];
        if (hiddenCount > 0) {
          footBtns.push(`<button class="btn btn-secondary btn-xs js-more-type-edits" data-gkey="${escapeHtml(grp.key)}" type="button">${escapeHtml(t("rev.showMore", { count: Math.min(50, hiddenCount) }))}</button>`);
          footBtns.push(`<button class="btn btn-ghost btn-xs js-all-type-edits" data-gkey="${escapeHtml(grp.key)}" type="button">${escapeHtml(t("rev.showAll", { count: grp.cards.length }))}</button>`);
        }
        if (!grp.hasPending && grp.cards.length > 3) {
          footBtns.push(`<button class="btn btn-ghost btn-xs js-toggle-type-expand" data-gkey="${escapeHtml(grp.key)}" type="button">${escapeHtml(t("rev.collapseTo3"))}</button>`);
        }
        if (footBtns.length) footHtml = `<div class="type-group-foot">${footBtns.join("")}</div>`;
      } else if (grp.cards.length > 3) {
        footHtml = `<div class="type-group-foot">
            <button class="btn btn-ghost btn-xs js-toggle-type-expand" data-gkey="${escapeHtml(grp.key)}" type="button">${escapeHtml(t("rev.showAllExamples", { count: grp.cards.length }))}</button>
          </div>`;
      }
      return `
        <section class="type-group ${isCollapsed ? "is-collapsed" : ""}">
          <div class="type-group-head">
            <button class="chapter-toggle type-toggle" data-gkey="${escapeHtml(grp.key)}" type="button" aria-expanded="${!isCollapsed}">
              ${SVG_CHEVRON}
              <span class="type-group-title">${escapeHtml(grp.label)} · ${grp.cards.length}</span>
            </button>
            <div class="chapter-actions">
              ${revertibleIds.length
                ? `<button class="btn btn-secondary btn-xs js-accept-type-group" data-gkey="${escapeHtml(grp.key)}" type="button" ${needsAcceptCount > 0 ? "" : "disabled"}>${escapeHtml(needsAcceptCount > 0 ? t("rev.acceptAllCount", { count: needsAcceptCount }) : t("rev.allAccepted"))}</button>`
                : ""}
            </div>
          </div>
          <div class="type-group-body">${cardsHtml}</div>
          ${footHtml}
        </section>`;
    }).join("");
  } else {
    const visible = filtered.slice(0, visibleLimit);
    const visibleSet = new Set(visible);
    const groupsMap = new Map();
    for (const c of filtered) {
      const ch = c.chapter || (c.kind === "metadata" ? t("rev.chapterBookData") : t("rev.chapterNone"));
      if (!groupsMap.has(ch)) groupsMap.set(ch, []);
      groupsMap.get(ch).push(c);
    }
    const groupsHtml = Array.from(groupsMap.entries()).map(([chapter, gCards]) => {
      const visibleCards = gCards.filter((c) => visibleSet.has(c));
      if (!visibleCards.length) return "";
      const isCollapsed = !state.expandedChapters.has(chapter);
      const revertibleCards = gCards.filter((c) => c.revertible !== false && c.p_idx != null && c.id && !c.native_skipped);
      const hasRevertible = revertibleCards.length > 0;
      const allGroupRejected = hasRevertible && revertibleCards.every((c) => c.decision === "rejected");
      const allGroupAccepted = hasRevertible && revertibleCards.every((c) => c.decision === "accepted");
      const cardsHtml = visibleCards.map(renderEditCardHtml).join("");
      const gDis = hasRevertible ? "" : `disabled title="${escapeHtml(t("rev.groupNoRevertibleTitle"))}"`;
      return `
      <section class="chapter-group ${isCollapsed ? "is-collapsed" : ""}">
        <div class="chapter-head">
          <button class="chapter-toggle" data-chapter="${escapeHtml(chapter)}" type="button" aria-expanded="${!isCollapsed}">
            ${SVG_CHEVRON}
            <span class="chapter-title-txt">${escapeHtml(chapter)}</span>
            <span class="chapter-cnt tabular">${gCards.length}</span>
          </button>
          <div class="chapter-actions">
            <button class="decision-btn is-accept ${allGroupAccepted ? "is-chosen" : ""}" data-group-decision="accepted" data-chapter="${escapeHtml(chapter)}" type="button" ${allGroupAccepted ? "disabled" : gDis}>${escapeHtml(allGroupAccepted ? t("rev.allAccepted") : t("rev.acceptAllCount", { count: revertibleCards.filter(c => c.decision !== "accepted").length }))}</button>
            <button class="decision-btn is-reject ${allGroupRejected ? "is-chosen" : ""}" data-group-decision="rejected" data-chapter="${escapeHtml(chapter)}" type="button" ${gDis}>${escapeHtml(t("rev.reject"))}</button>
          </div>
        </div>
        <div class="chapter-body">${cardsHtml}</div>
      </section>`;
    }).join("");
    const remaining = filtered.length - visible.length;
    const moreHtml = remaining > 0
      ? `<div class="edits-more-bar">
          <button class="btn btn-secondary btn-sm js-more-edits" type="button">${escapeHtml(t("rev.showMore", { count: Math.min(50, remaining) }))}</button>
          <button class="btn btn-ghost btn-sm js-all-edits" type="button">${escapeHtml(t("rev.showAll", { count: filtered.length }))}</button>
        </div>`
      : "";
    bodyHtml = groupsHtml + moreHtml;
  }

  feed.innerHTML = `<div class="edits-feed-inner">${bodyHtml}</div>`;
}

// Раскрывает карточку правки, если она скрыта лимитом/свёрнутой группой, и прокручивает к ней.
export function revealEditCard(editId) {
  if (!editId) return false;
  const feed = $("edits-feed");
  if (!feed) return false;
  let card = findEditCardEl(feed, editId);
  if (!card) {
    const pv = state.activePreview;
    const edits = (pv && pv.edits) || [];
    const fKind = state.editFilter;
    const q = (state.editQuery || "").trim().toLowerCase();
    const filtered = edits.filter((c) => {
      if (fKind === "review") {
        if (c.decision !== "pending") return false;
      } else if (fKind !== "all" && c.kind !== fKind) {
        return false;
      }
      if (q) {
        const hay = `${c.reason || ""} ${c.summary || ""} ${c.before || ""} ${c.after || ""} ${c.chapter || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    const idx = filtered.findIndex((c) => c.id === editId);
    if (idx < 0) return false;
    const target = filtered[idx];
    let changed = false;
    if (state.editsGrouping === "type") {
      const gkey = editTypeGroupKey(target);
      const groupCards = filtered.filter((c) => editTypeGroupKey(c) === gkey);
      const gIdx = groupCards.findIndex((c) => c.id === editId);
      const needed = gIdx + 1;
      if ((Number(state.editsVisibleLimit) || 50) < needed) {
        state.editsVisibleLimit = needed;
        changed = true;
      }
      if (!state.expandedTypeGroups.has(gkey)) {
        state.expandedTypeGroups.add(gkey);
        changed = true;
      }
      if (state.collapsedTypeGroups.has(gkey)) {
        state.expandedTypes.add(gkey);
        changed = true;
      }
    } else {
      const needed = idx + 1;
      if ((Number(state.editsVisibleLimit) || 50) < needed) {
        state.editsVisibleLimit = needed;
        changed = true;
      }
      const ch = target.chapter || (target.kind === "metadata" ? t("rev.chapterBookData") : t("rev.chapterNone"));
      if (!state.expandedChapters.has(ch)) {
        state.expandedChapters.add(ch);
        changed = true;
      }
    }
    if (changed) renderEditsFeed();
    card = findEditCardEl(feed, editId);
  }
  if (!card) return false;
  card.scrollIntoView({ behavior: "smooth", block: "center" });
  return true;
}

export function jumpToTextInBook(needle) {
  const clean = (needle || "").trim().toLowerCase();
  if (!clean) return;
  const container = state.bookMode === "compare" ? $("book-compare-grid") : $("book-reader-content");
  document.querySelectorAll("#panel-reader .live-hit").forEach((el) => el.classList.remove("live-hit"));
  const selector = state.bookMode === "compare" ? ".cmp-right[data-search]" : "[data-search]";
  const nodes = container.querySelectorAll(selector);
  const sub = clean.slice(0, 32);
  let hit = null;
  for (const el of nodes) {
    const ds = (el.dataset.search || "").toLowerCase();
    if (ds.includes(sub)) {
      hit = el;
      break;
    }
  }
  if (hit) {
    hit.classList.add("live-hit");
    hit.scrollIntoView({ behavior: "smooth", block: "center" });
    setTimeout(() => hit.classList.remove("live-hit"), 2600);
  }
}

export function updateBookEditableState() {
  const editableVal = isActiveBookProcessing() ? "false" : "true";
  document.querySelectorAll("#book-compare-grid [data-p-idx], #book-reader-content [data-p-idx]").forEach((node) => {
    node.setAttribute("contenteditable", editableVal);
    node.setAttribute("spellcheck", "false");
  });
}

export function setBookMode(mode) {
  state.bookMode = mode === "single" ? "single" : "compare";
  document.querySelectorAll("#book-view-modes .seg-btn").forEach((b) => {
    b.classList.toggle("is-active", b.dataset.bookMode === state.bookMode);
  });
  $("book-compare-wrap").classList.toggle("hidden", state.bookMode === "single");
  $("book-reader-scroll").classList.toggle("hidden", state.bookMode !== "single");
  $("book-scope-modes").classList.toggle("hidden", state.bookMode === "single");
  $("btn-prev-change").disabled = state.bookMode === "single";
  $("btn-next-change").disabled = state.bookMode === "single";
}

export function setBookScope(scope) {
  state.bookScope = scope === "changes" ? "changes" : "all";
  document.querySelectorAll("#book-scope-modes .seg-btn").forEach((b) => {
    b.classList.toggle("is-active", b.dataset.bookScope === state.bookScope);
  });
  $("book-compare-grid").classList.toggle("only-changes", state.bookScope === "changes");
  if (_activeChangeRow) _activeChangeRow.classList.remove("is-active-change");
  invalidateChangeRowsCache();
  state.activeChangePos = -1;
}

export function navigateChange(delta) {
  if (state.bookMode !== "compare") setBookMode("compare");
  const grid = $("book-compare-grid");
  if (!_changedRowsCache) {
    _changedRowsCache = Array.from(grid.querySelectorAll(".cmp-row.is-changed"));
  }
  const rows = _changedRowsCache;
  if (!rows.length) {
    showToast(t("rev.noChangesYetToast"), "info");
    return;
  }
  if (_activeChangeRow) _activeChangeRow.classList.remove("is-active-change");
  if (state.activeChangePos < 0) {
    state.activeChangePos = delta >= 0 ? 0 : rows.length - 1;
  } else {
    state.activeChangePos = (state.activeChangePos + delta + rows.length) % rows.length;
  }
  const target = rows[state.activeChangePos];
  target.classList.add("is-active-change");
  _activeChangeRow = target;
  target.scrollIntoView({ behavior: "smooth", block: "center" });
  $("book-change-counter").textContent = `${state.activeChangePos + 1} / ${rows.length}`;
}

export function updateMetaSummaryLine() {
  const titleVal = ($("meta-title") ? $("meta-title").value : "").trim();
  const f = ($("meta-first") ? $("meta-first").value : "").trim();
  const l = ($("meta-last") ? $("meta-last").value : "").trim();
  const author = normalizeAuthorParts(f, l);
  let line = t("reader.aboutBook");
  if (titleVal && !isPlaceholderAuthor(author)) line = t("reader.aboutBookFull", { title: titleVal, author });
  else if (titleVal) line = t("reader.aboutBookNoAuthor", { title: titleVal });
  else line = t("reader.aboutBookAuthorOnly", { author });
  if ($("meta-summary-line")) $("meta-summary-line").textContent = line;
}

export function hydrateXmlTabFromPreview(pv, highlightText = "") {
  if (!pv || !pv.ok) return;
  $("xml-right-book").innerHTML = pv.reader_html || "";
  const ed = $("xml-editor");
  if (document.activeElement !== ed || highlightText) {
    // Не затираем несохранённую ручную правку XML ленивой гидрацией.
    if (!(state.xmlUserEdited && ed.value.trim() && !highlightText)) {
      ed.value = pv.editor_xml || "";
      state.xmlUserEdited = false;
    }
    syncXmlHighlight();
  }
  renderDiffLines(pv.diff_lines || [], pv.diff_added || 0, pv.diff_removed || 0);
  state.xmlDirty = false;
}

// Применение payload превью ко всем вкладкам

export function applyPreviewPayload(pv, highlightText = "") {
  if (!pv || !pv.ok) return;
  state.activePreview = pv;
  if (!state.running) syncPreviewStepper(pv, pv.id);
  syncActiveQueueReviewCount(pv);
  updateWorkspaceVisibility();
  syncActiveBookHeader();
  refreshCostEstimate();
  const bstatModal = $("modal-book-stats");
  if (bstatModal && !bstatModal.classList.contains("hidden") && !state._statsFromLibrary) {
    const liveStats = getActiveBookStats();
    if (liveStats) renderBookStatsModal(liveStats);
  }

  // Метаданные
  const m = pv.metadata || {};
  if (document.activeElement !== $("meta-title")) $("meta-title").value = m.title || "";
  const firstVal = normalizeAuthorField(m.first_name);
  const lastVal = normalizeAuthorField(m.last_name);
  if (document.activeElement !== $("meta-first")) $("meta-first").value = firstVal;
  if (document.activeElement !== $("meta-last")) $("meta-last").value = lastVal;
  $("meta-first").placeholder = firstVal ? "" : t("reader.noAuthorPlaceholder");
  $("meta-last").placeholder = lastVal ? "" : t("reader.noAuthorPlaceholder");
  updateMetaSummaryLine();

  // Читалка + сравнение До / После (ленивый рендер: только на активной вкладке «В тексте»)
  const chgCount = Number(pv.compare_changed || 0);
  $("tab-book-badge").textContent = String(chgCount);
  $("book-change-counter").textContent = t("rev.editsCounter", { count: chgCount });
  if (state.activeTab === "reader" || highlightText) {
    const activeInCompare = $("book-compare-grid").contains(document.activeElement);
    const activeInSingle = $("book-reader-content").contains(document.activeElement);
    let readerRendered = false;
    if (!activeInSingle || highlightText) {
      $("book-reader-content").innerHTML = pv.reader_html || "";
      readerRendered = true;
    }
    if (!activeInCompare || highlightText) {
      $("book-compare-grid").innerHTML = pv.compare_html || `<div class="empty-state cmp-empty-state"><h3>${escapeHtml(t("reader.noContent"))}</h3></div>`;
      $("book-compare-grid").classList.toggle("only-changes", state.bookScope === "changes");
      readerRendered = true;
    }
    state.activeChangePos = -1;
    state.readerDirty = false;
    invalidateChangeRowsCache();
    if (readerRendered) updateBookEditableState();
  } else {
    state.readerDirty = true;
  }

  const xmlText = pv.editor_xml || "";
  const lineCount = xmlText ? xmlText.split("\n").length : 0;
  $("xml-cursor-info").textContent = t("xml.cursorInfo", { lines: lineCount, chars: xmlText.length });

  // Валидация
  // A2: различаем корректность XML и соответствие схеме FictionBook (XSD).
  const v = pv.validation || { ok: true };
  const xsdTitle = String(v.message || t("xml.errStructure"));
  const badgeText = v.ok ? t("xml.validBadge") : t("xml.invalidBadge");
  $("xml-valid-badge").className = `xml-badge ${v.ok ? "is-ok" : "is-err"}`;
  $("xml-valid-badge").textContent = badgeText;
  $("xml-valid-badge").title = v.ok ? "" : xsdTitle;
  const dot = $("tab-xml-dot");
  dot.className = `xml-valid-dot ${v.ok ? "is-ok" : "is-err"}`;
  dot.innerHTML = v.ok ? icon("check", "xs") : icon("alert", "xs");
  dot.title = v.ok ? t("xml.validBadge") : t("xml.invalidTitle", { msg: xsdTitle });

  // Ленивая гидрация вкладки XML / Diff (только если открыта, иначе при переключении)
  if (state.activeTab === "xml") {
    hydrateXmlTabFromPreview(pv, highlightText);
  } else {
    state.xmlDirty = true;
    // Редактор лениво пуст, пока вкладку XML не открыли: пустое значение — не правка,
    // а несохранённую ручную правку не стираем (её флешит debounce или сохранение).
    if (!(state.xmlUserEdited && $("xml-editor").value.trim())) {
      $("xml-editor").value = "";
      state.xmlUserEdited = false;
      $("xml-highlight").innerHTML = "";
      $("xml-gutter").textContent = "1";
      $("xml-right-book").innerHTML = "";
      $("xml-right-diff").innerHTML = "";
    }
  }

  // Правки Было -> Стало (ленивый рендер: только на активной вкладке «Список»)
  if (state.activeTab === "edits") {
    state.editsDirty = false;
    renderEditsFeed();
  } else {
    state.editsDirty = true;
  }

  // Журнал (ограничен MAX_LOG_ENTRIES и рендерится лениво при скрытой вкладке)
  if (Array.isArray(pv.log_entries)) {
    state.logEntries = pv.log_entries.slice(-MAX_LOG_ENTRIES);
  } else if (Array.isArray(pv.logs)) {
    state.logEntries = pv.logs.slice(-MAX_LOG_ENTRIES).map((line) => {
      const p = classifyLogLine(line);
      return { level: p.lvl, text: p.msg, detail: "" };
    });
  }
  if (Array.isArray(pv.logs)) {
    state.logLines = pv.logs.slice(-MAX_LOG_ENTRIES);
  }
  trimLogBuffers();
  if (state.activeTab === "log") {
    state.logDirty = false;
    renderLogs();
  } else {
    state.logDirty = true;
  }

  if (highlightText && state.activeTab === "reader" && $("chk-book-follow").checked) {
    jumpToTextInBook(highlightText);
  }
}

export function renderDiffLines(lines, added, removed) {
  $("xml-diff-counts").textContent = (added || removed) ? `+${added} / −${removed}` : "";
  const wrapCls = $("chk-diff-wrap").checked ? "is-wrap" : "is-nowrap";
  const diffBox = $("xml-right-diff");
  diffBox.innerHTML = lines.map(([text, tag]) => {
    const cls = tag === "diff_add" ? "diff-add"
      : tag === "diff_del" ? "diff-del"
      : tag === "diff_hunk" ? "diff-hunk"
      : tag === "diff_hdr" ? "diff-hdr" : "diff-ctx";
    return `<div class="diff-line ${cls} ${wrapCls}">${escapeHtml(text)}</div>`;
  }).join("");
}

export function getNormalizedLogEntries() {
  if (Array.isArray(state.logEntries) && state.logEntries.length) {
    return state.logEntries.map((e) => {
      const rawLvl = String(e.level || "info").toLowerCase();
      const lvl = rawLvl === "error" ? "error" : (rawLvl === "warning" || rawLvl === "warn") ? "warning" : "info";
      return {
        lvl,
        tag: lvl === "error" ? t("log.tagError") : lvl === "warning" ? t("log.tagWarn") : t("log.tagEvent"),
        text: String(e.text || ""),
        detail: String(e.detail || ""),
      };
    });
  }
  return (state.logLines || []).map((line) => {
    const p = classifyLogLine(line);
    return {
      lvl: p.lvl,
      tag: p.lvl === "error" ? t("log.tagError") : p.lvl === "warning" ? t("log.tagWarn") : t("log.tagEvent"),
      text: p.msg,
      detail: "",
    };
  });
}

export function renderLogs() {
  const box = $("log-output");
  if (!box) return;
  const f = state.logFilter || "all";
  const allEntries = getNormalizedLogEntries().slice(-MAX_LOG_ENTRIES);
  const visible = allEntries.filter((entry) => f === "all" || entry.lvl === f).slice(-MAX_LOG_ENTRIES);
  if (!visible.length) {
    box.innerHTML = `
      <div class="log-output-inner">
        <div class="empty-state">
          <h3>${escapeHtml(allEntries.length ? t("log.emptyFilteredTitle") : t("log.emptyAllTitle"))}</h3>
          <p>${escapeHtml(allEntries.length ? t("log.emptyFilteredDesc") : t("log.emptyAllDesc"))}</p>
        </div>
      </div>`;
    return;
  }
  const rowsHtml = visible.map((entry) => {
    const cls = entry.lvl === "error" ? "is-err" : entry.lvl === "warning" ? "is-warn" : "";
    const detailBlock = entry.detail
      ? `<details class="log-detail-box"><summary>${escapeHtml(t("log.detailsSummary"))}</summary><pre class="log-detail-pre">${escapeHtml(entry.detail)}</pre></details>`
      : "";
    return `
      <div class="log-row ${cls}">
        <div class="log-row-main">
          <span class="log-lvl-tag">${escapeHtml(entry.tag)}</span>
          <span class="log-msg-txt">${escapeHtml(entry.text)}</span>
        </div>
        ${detailBlock}
      </div>`;
  }).join("");
  box.innerHTML = `<div class="log-output-inner">${rowsHtml}</div>`;
  if ($("chk-log-autoscroll").checked) {
    box.scrollTop = box.scrollHeight;
  }
}

export let _monoMeasureCanvas = null;

export let _xmlWrapMirror = null;

export function getMonoCharWidth(el) {
  if (!_monoMeasureCanvas) _monoMeasureCanvas = document.createElement("canvas");
  const ctx = _monoMeasureCanvas.getContext("2d");
  const cs = getComputedStyle(el);
  ctx.font = `${cs.fontSize || "12.5px"} ${cs.fontFamily || "monospace"}`;
  return ctx.measureText("M").width || 7.5;
}

export function syncXmlGutter() {
  const ed = $("xml-editor");
  const gutter = $("xml-gutter");
  if (!ed || !gutter) return;
  const lines = (ed.value || "").split("\n");
  const wrapOn = $("xml-editor-wrap").classList.contains("is-wrap");
  const cs = getComputedStyle(ed);
  const padL = parseFloat(cs.paddingLeft) || 14;
  const padR = parseFloat(cs.paddingRight) || 14;
  const contentW = ed.clientWidth - padL - padR;

  if (wrapOn && contentW > 60 && lines.length <= 2500) {
    if (!_xmlWrapMirror) {
      _xmlWrapMirror = document.createElement("div");
      _xmlWrapMirror.setAttribute("aria-hidden", "true");
      _xmlWrapMirror.style.cssText = "position:fixed;top:-99999px;left:-99999px;visibility:hidden;pointer-events:none;box-sizing:content-box;";
      document.body.appendChild(_xmlWrapMirror);
    }
    _xmlWrapMirror.style.width = `${contentW}px`;
    _xmlWrapMirror.style.fontFamily = cs.fontFamily;
    _xmlWrapMirror.style.fontSize = cs.fontSize;
    _xmlWrapMirror.style.lineHeight = cs.lineHeight;
    _xmlWrapMirror.style.tabSize = cs.tabSize || "2";
    _xmlWrapMirror.style.whiteSpace = "pre-wrap";
    _xmlWrapMirror.style.wordBreak = "break-word";
    _xmlWrapMirror.style.overflowWrap = "break-word";
    _xmlWrapMirror.innerHTML = lines.map((l) => `<div>${l ? escapeHtml(l) : "&nbsp;"}</div>`).join("");

    const fontPx = parseFloat(cs.fontSize) || 12.5;
    const lineH = parseFloat(cs.lineHeight) || (fontPx * 1.55);
    const out = [];
    const kids = _xmlWrapMirror.children;
    for (let i = 0; i < kids.length; i += 1) {
      out.push(String(i + 1));
      const h = kids[i].getBoundingClientRect().height;
      const rows = Math.max(1, Math.round(h / lineH));
      for (let k = 1; k < rows; k += 1) out.push("");
    }
    _xmlWrapMirror.innerHTML = "";
    gutter.textContent = out.join("\n");
    gutter.scrollTop = ed.scrollTop;
    return;
  }

  let charsPerLine = 0;
  if (wrapOn && contentW > 80) {
    charsPerLine = Math.max(20, Math.floor(contentW / getMonoCharWidth(ed)));
  }
  const out = [];
  for (let i = 0; i < lines.length; i += 1) {
    out.push(String(i + 1));
    if (charsPerLine > 0 && lines[i].length > charsPerLine) {
      const extra = Math.ceil(lines[i].length / charsPerLine) - 1;
      for (let k = 0; k < extra; k += 1) out.push("");
    }
  }
  gutter.textContent = out.join("\n");
  gutter.scrollTop = ed.scrollTop;
}

export function syncXmlHighlight() {
  const ed = $("xml-editor");
  const hi = $("xml-highlight");
  hi.innerHTML = highlightXml(ed.value) + "\n";
  hi.scrollTop = ed.scrollTop;
  hi.scrollLeft = ed.scrollLeft;
  syncXmlGutter();
}

// Переключение вкладок и XML-режимов

export function switchTab(tabName) {
  state.activeTab = tabName;
  if ((tabName === "reader" || tabName === "xml") && state.bookCompareDirty && state.activeId && api() && api().refresh_item_preview) {
    state.bookCompareDirty = false;
    api().refresh_item_preview(state.activeId).then((r) => {
      if (r && r.ok && r.preview && r.preview.ok) applyPreviewPayload(r.preview);
    }).catch(() => {});
  }
  document.querySelectorAll(".tab-btn").forEach((b) => {
    const isAct = b.dataset.tab === tabName;
    b.classList.toggle("is-active", isAct);
    b.setAttribute("aria-selected", isAct ? "true" : "false");
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("is-active", p.id === `panel-${tabName}`);
  });
  if (tabName === "reader") {
    if (state.readerDirty && state.activePreview) {
      const pv = state.activePreview;
      $("book-reader-content").innerHTML = pv.reader_html || "";
      $("book-compare-grid").innerHTML = pv.compare_html || `<div class="empty-state cmp-empty-state"><h3>${escapeHtml(t("reader.noContent"))}</h3></div>`;
      $("book-compare-grid").classList.toggle("only-changes", state.bookScope === "changes");
      state.activeChangePos = -1;
      state.readerDirty = false;
      invalidateChangeRowsCache();
      updateBookEditableState();
    }
  } else if (tabName === "edits") {
    if (state.editsDirty) {
      state.editsDirty = false;
      renderEditsFeed();
    }
  } else if (tabName === "xml") {
    if (state.xmlDirty && state.activePreview) {
      hydrateXmlTabFromPreview(state.activePreview);
    }
  } else if (tabName === "log") {
    if (state.logDirty) {
      state.logDirty = false;
      renderLogs();
    }
  }
  requestAnimationFrame(() => {
    updateTabIndicator();
    if (tabName === "xml") syncXmlGutter();
    if (tabName === "log" && $("chk-log-autoscroll").checked) {
      $("log-output").scrollTop = $("log-output").scrollHeight;
    }
  });
}

export function setXmlMode(mode) {
  state.xmlMode = mode;
  document.querySelectorAll("#xml-view-modes .seg-btn").forEach((b) => {
    b.classList.toggle("is-active", b.dataset.xmlMode === mode);
  });
  const left = $("split-left");
  const right = $("split-right");
  const handle = $("splitter-handle");
  const bookPane = $("xml-right-book");
  const diffPane = $("xml-right-diff");

  if (mode === "xml") {
    left.classList.remove("hidden");
    left.style.flex = "1";
    right.classList.add("hidden");
    handle.classList.add("hidden");
  } else if (mode === "diff") {
    left.classList.remove("hidden");
    right.classList.remove("hidden");
    handle.classList.remove("hidden");
    $("split-right-title").textContent = t("xml.splitRightDiff");
    bookPane.classList.add("hidden");
    diffPane.classList.remove("hidden");
  } else {
    left.classList.remove("hidden");
    right.classList.remove("hidden");
    handle.classList.remove("hidden");
    $("split-right-title").textContent = t("xml.splitRightPreview");
    bookPane.classList.remove("hidden");
    diffPane.classList.add("hidden");
  }
  requestAnimationFrame(syncXmlGutter);
}

// Перетаскиваемый сплиттер

export function initSplitter() {
  const handle = $("splitter-handle");
  const container = $("split-container");
  const left = $("split-left");
  const right = $("split-right");
  let dragging = false;

  handle.addEventListener("mousedown", (e) => {
    dragging = true;
    handle.classList.add("is-dragging");
    e.preventDefault();
  });
  window.addEventListener("mousemove", (e) => {
    if (!dragging) return;
    const rect = container.getBoundingClientRect();
    const offset = e.clientX - rect.left;
    const minW = 220;
    const clamped = Math.max(minW, Math.min(rect.width - minW - 6, offset));
    const pct = (clamped / rect.width) * 100;
    left.style.flex = `0 0 ${pct.toFixed(2)}%`;
    right.style.flex = "1 1 auto";
  });
  window.addEventListener("mouseup", () => {
    if (dragging) {
      dragging = false;
      handle.classList.remove("is-dragging");
      if (state.activeTab === "xml") syncXmlGutter();
    }
  });
}

// Телеметрия, ETA и соединённый 7-этапный степпер
