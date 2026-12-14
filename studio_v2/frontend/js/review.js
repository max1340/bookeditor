/* Модуль review.js — выделен из прежнего app.js без изменения поведения (no build step). */
"use strict";

import { $, MAX_LOG_ENTRIES, SVG_ALERT, SVG_CHECK_SM, SVG_CHECK_XS, SVG_CHEVRON, SVG_X_SM, SVG_X_XS, state } from "./state.js";
import { classifyLogLine, escapeHtml, formatFileSize, normalizeAuthorDisplay, ruPlural } from "./utils.js";
import { api } from "./api.js";
import { cancelScheduledRenders, renderCoverTileHtml, syncRunControls, trimLogBuffers } from "./progress.js";
import { getActiveBookStats, handleRunClick, refreshCostEstimate, renderBookStatsModal } from "./settings.js";
import { refreshLibraryQuiet, showToast, syncActiveBookHeader, updateRunButtonLabel, updateWorkspaceVisibility } from "./main.js";

export function updateTabIndicator() {
  const isSub = state.activeTab === "xml" || state.activeTab === "log";
  if ($("review-main-nav")) $("review-main-nav").classList.toggle("hidden", isSub);
  if ($("subview-back-bar")) $("subview-back-bar").classList.toggle("hidden", !isSub);
  if ($("subview-title") && isSub) {
    $("subview-title").textContent = state.activeTab === "xml" ? "Код книги (XML)" : "Журнал работы";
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

export function renderQueue() {
  updateWorkspaceVisibility();
  updateRunButtonLabel();
  syncActiveBookHeader();
  refreshCostEstimate();
  const list = $("queue-list");
  const count = state.queue.length;
  const word = count % 10 === 0 || (count % 10 >= 5 && count % 10 <= 9) || (count % 100 >= 11 && count % 100 <= 14)
    ? "файлов"
    : count % 10 === 1 ? "файл" : "файла";
  $("queue-count").textContent = `${count} ${word}`;
  syncRunControls();

  if (!count) {
    list.innerHTML = '<div class="queue-empty">Добавьте книгу через центр окна.</div>';
    return;
  }

  list.innerHTML = state.queue.map((it) => {
    const sel = it.id === state.activeId ? "is-selected" : "";
    const doneRev = it.status === "done" ? Number(it.pending_review_count || 0) : 0;
    const stCls = it.status === "running" ? "is-running"
      : it.status === "done" ? (doneRev > 0 ? "is-review" : "is-done")
      : it.status === "error" ? "is-error"
      : (it.status === "stopped" || it.has_checkpoint) ? "is-stopped" : "";
    const statusIcon = (it.status === "done" && doneRev === 0)
      ? SVG_CHECK_XS
      : '<span class="q-status-dot" aria-hidden="true"></span>';

    const pct = Number(it.checkpoint_pct || 0);
    let shortStatus = "В очереди";
    if (it.status === "running") {
      shortStatus = state.lastPct > 0 ? `Обработка · ${state.lastPct}%` : "В работе";
    } else if (it.status === "stopped") {
      shortStatus = pct > 0 ? `Приостановлено · ${pct}%` : "Приостановлено";
    } else if (it.status === "done") {
      const rev = Number(it.pending_review_count || 0);
      shortStatus = rev > 0 ? `Проверить: ${rev}` : "Готово";
    } else if (it.status === "error") {
      shortStatus = "Ошибка";
    } else if (it.has_checkpoint) {
      shortStatus = pct > 0 ? `Можно продолжить · ${pct}%` : "Можно продолжить";
    }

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
      ? `<span class="q-ckpt-meta">Порция ${Math.min(ckptDone, ckptTotal)} из ${ckptTotal}</span>`
      : "";
    const checkpointHtml = it.has_checkpoint && it.status !== "running" ? `
        <div class="q-ckpt-block">
          ${ckptMeta}
          <span class="q-ckpt-actions">
            <button class="q-ckpt-btn is-primary" type="button" data-ckpt-resume="${escapeHtml(it.id)}">Продолжить</button>
            <button class="q-ckpt-btn is-secondary" type="button" data-ckpt-restart="${escapeHtml(it.id)}">Начать заново</button>
          </span>
        </div>` : "";
    return `
      <div class="q-card ${sel}" data-id="${escapeHtml(it.id)}">
        <div class="q-cover-slot" aria-hidden="true">${renderCoverTileHtml(it)}</div>
        <div class="q-card-body">
          <div class="q-top">
            <span class="q-name" title="${escapeHtml(it.path || displayTitle)}">${escapeHtml(displayTitle)}</span>
            <button class="q-rm" data-rm="${escapeHtml(it.id)}" type="button" title="Удалить из очереди" aria-label="Удалить ${escapeHtml(displayTitle)} из очереди">${SVG_X_SM}</button>
          </div>
          <div class="q-author-line" title="${escapeHtml(subLine)}">${escapeHtml(subLine)}</div>
          <div class="q-meta-row">
            <span class="q-status ${stCls}">${statusIcon}<span>${escapeHtml(shortStatus)}</span></span>
          </div>
        </div>
        ${checkpointHtml}
      </div>
    `;
  }).join("");

  list.querySelectorAll(".q-card").forEach((card) => {
    card.addEventListener("click", async (ev) => {
      if (ev.target && ev.target.closest(".q-rm, .q-ckpt-resume, .q-ckpt-restart")) return;
      const id = card.dataset.id;
      if (id && api()) {
        state.libraryOpen = false;
        const switched = state.activeId !== id;
        if (switched) {
          state.collapsedChapters.clear();
          state.editsVisibleLimit = 50;
          state.workspaceForceReview = false;
          state.lastRunResult = null;
        }
        state.activeId = id;
        if (switched) {
          clearPreview(true);
        }
        renderQueue();
        const payload = await api().select_item(id);
        if (state.activeId !== id) return;
        if (payload && payload.ok) applyPreviewPayload(payload);
      }
    });
  });
  list.querySelectorAll(".q-rm").forEach((btn) => {
    btn.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      if (!api()) return;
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
  list.querySelectorAll("[data-ckpt-resume]").forEach((btn) => {
    btn.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      if (state.running) return;
      state.activeId = btn.dataset.ckptResume;
      state.checkpointAction = "resume";
      await handleRunClick();
    });
  });
  list.querySelectorAll("[data-ckpt-restart]").forEach((btn) => {
    btn.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      if (state.running) return;
      state.activeId = btn.dataset.ckptRestart;
      state.checkpointAction = "restart";
      await handleRunClick();
    });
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
        <h3>Открываю книгу…</h3>
        <p>Подготавливаю текст и структуру выбранной книги.</p>
      </div>
    </div>`
    : `
    <div class="edits-feed-inner">
      <div class="empty-state">
        <h3>Правки появятся здесь в понятном виде «Было → Стало»</h3>
        <p>Нажмите «Запустить обработку», чтобы увидеть каждую правку текста, склеенную строку и найденную главу без единого тега XML.</p>
      </div>
    </div>`;
  $("book-reader-content").innerHTML = isLoading
    ? '<div class="empty-state"><h3>Открываю книгу…</h3><p>Подготавливаю текст и структуру выбранной книги.</p></div>'
    : '<div class="empty-state"><h3>Книга не выбрана</h3><p>Выберите или перетащите книгу слева для чтения и редактирования.</p></div>';
  $("book-compare-grid").innerHTML = isLoading
    ? '<div class="empty-state cmp-empty-state"><h3>Открываю книгу…</h3><p>Подготавливаю текст и структуру выбранной книги.</p></div>'
    : '<div class="empty-state cmp-empty-state"><h3>Книга не выбрана</h3><p>Добавьте книгу слева, чтобы видеть рядом старую версию и все внесённые исправления.</p></div>';
  $("tab-book-badge").textContent = "0";
  $("book-change-counter").textContent = "Правок: 0";
  if ($("meta-summary-line")) $("meta-summary-line").textContent = "О книге";
  state.activeChangePos = -1;
  $("xml-editor").value = "";
  $("xml-highlight").innerHTML = "";
  $("xml-gutter").textContent = "1";
  $("xml-right-book").innerHTML = "";
  $("xml-right-diff").innerHTML = "";
  $("xml-valid-badge").className = "xml-badge";
  $("xml-valid-badge").textContent = "Ожидание файла";
  const dot = $("tab-xml-dot");
  dot.className = "xml-valid-dot";
  dot.textContent = "·";
  dot.title = "Состояние структуры XML";
  $("xml-diff-counts").textContent = "";
  $("meta-title").value = "";
  $("meta-first").value = "";
  $("meta-last").value = "";
  renderLogs();
}

// Вкладка 1: Понятные карточки «Было → Стало», фильтры со счётчиками и главы

export const KIND_LABELS = {
  heading: "Глава",
  ocr: "OCR-склейка",
  link: "Ссылка",
  metadata: "Метаданные",
  structure: "Структура",
  typography: "Типографика",
  proofread: "Корректура",
  manual: "Вручную",
  edit: "Правка",
};

export function updateEditFilterCounts(cards) {
  const list = cards || [];
  const counts = { all: list.length, review: 0 };
  for (const c of list) {
    const k = c.kind || "edit";
    counts[k] = (counts[k] || 0) + 1;
    if (c.decision === "pending") counts.review += 1;
  }
  const revPill = $("pill-filter-review");
  if (revPill) {
    revPill.classList.toggle("hidden", counts.review === 0);
    const rc = $("review-cnt-pill");
    if (rc) rc.textContent = String(counts.review);
  }
  document.querySelectorAll("#edit-filters .filter-pill").forEach((pill) => {
    const kind = pill.dataset.kind;
    const cnt = counts[kind] || 0;
    const badge = pill.querySelector(".fp-cnt");
    if (badge) badge.textContent = String(cnt);
    pill.classList.toggle("is-zero", kind !== "all" && kind !== "review" && cnt === 0);
  });
  updateAcceptAllButton(list);
  const accConfBtn = $("btn-accept-confident");
  if (accConfBtn) {
    const unacceptedConf = list.filter((c) => c.confidence === "confident" && c.decision !== "accepted" && c.revertible !== false).length;
    const hasPendingRev = counts.review > 0;
    accConfBtn.classList.toggle("hidden", !unacceptedConf && !hasPendingRev);
    accConfBtn.disabled = unacceptedConf === 0;
    accConfBtn.title = unacceptedConf > 0
      ? `Применить уверенные правки (${unacceptedConf})`
      : "Все уверенные правки уже применены";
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

function syncActiveQueueReviewCount(pv = null) {
  const src = pv || state.activePreview;
  if (!src || !state.queue || !state.queue.length) return;
  const id = src.id || state.activeId;
  const idx = state.queue.findIndex((x) => x && x.id === id);
  if (idx < 0) return;
  const pending = pendingCountFromPreview(src);
  const it = state.queue[idx];
  const editsTotal = Array.isArray(src.edits) ? src.edits.length : Number(it.edits_total || 0);
  if (Number(it.pending_review_count || 0) !== pending || Number(it.edits_total || 0) !== editsTotal) {
    it.pending_review_count = pending;
    it.edits_total = editsTotal;
    renderQueue();
  }
  syncActiveBookHeader();
}

function applyLibraryFromResponse(res) {
  if (res && Array.isArray(res.library)) {
    state.library = res.library;
    renderLibraryShelf();
  } else {
    refreshLibraryQuiet();
  }
}

export async function handleEditDecision(editId, decision) {
  if (!api() || !state.activeId || !editId) return;
  if (state.running) {
    showToast("Дождитесь завершения текущей обработки", "info");
    return;
  }
  const feed = $("edits-feed");
  const prevScroll = feed ? feed.scrollTop : 0;
  const res = await api().set_edit_decision(state.activeId, editId, decision);
  if (res && res.ok) {
    if (res.preview && res.preview.ok) {
      applyPreviewPayload(res.preview);
      if (feed) feed.scrollTop = prevScroll;
    }
    applyLibraryFromResponse(res);
    showToast(decision === "rejected" ? "Правка отклонена" : "Правка принята", "ok");
  } else if (res && res.message) {
    showToast(res.message, "warn");
  }
}

export async function handleBulkDecision(editIds, decision, label = "") {
  if (!api() || !state.activeId || !editIds || !editIds.length) return;
  if (state.running) {
    showToast("Дождитесь завершения текущей обработки", "info");
    return;
  }
  const feed = $("edits-feed");
  const prevScroll = feed ? feed.scrollTop : 0;
  const res = await api().set_edits_decision_bulk(state.activeId, editIds, decision);
  if (res && res.ok) {
    if (res.preview && res.preview.ok) {
      applyPreviewPayload(res.preview);
      if (feed) feed.scrollTop = prevScroll;
    }
    applyLibraryFromResponse(res);
    const word = decision === "rejected" ? "Отклонено" : "Принято";
    showToast(`${word}${label ? ` (${label})` : ""}: ${res.updated || editIds.length}`, "ok");
  } else if (res && res.message) {
    showToast(res.message, "warn");
  }
}

export async function handleFastBatch(ids) {
  if (!api() || !state.activeId || state.running || !ids.length) return;
  const itemId = state.activeId;
  const res = await api().accept_edits_batch(itemId, ids, "accepted");
  if (!res || !res.ok) return;
  const prev = res.prev_decisions || {};
  requestAnimationFrame(() => {
    applyLocalDecisions(Object.keys(prev), "accepted");
    state.bookCompareDirty = true;
    recomputePreviewPending(state.activePreview);
    renderEditsFeed();
    syncActiveQueueReviewCount();
  });
  applyLibraryFromResponse(res);
  showToast(`Принято: ${Object.keys(prev).length}`, "ok", {
    label: "Отменить",
    onClick: async () => {
      const r = await api().restore_decisions_batch(itemId, prev);
      if (r && r.ok) {
        for (const c of (state.activePreview && state.activePreview.edits) || []) {
          if (prev[c.id]) c.decision = prev[c.id];
        }
        recomputePreviewPending(state.activePreview);
        renderEditsFeed();
        syncActiveQueueReviewCount();
        applyLibraryFromResponse(r);
      }
    },
  });
}

export async function handleAcceptConfident() {
  if (!api() || !state.activeId || state.running) return;
  const feed = $("edits-feed");
  const prevScroll = feed ? feed.scrollTop : 0;
  const res = await api().accept_confident_edits(state.activeId);
  if (res && res.ok) {
    if (res.preview && res.preview.ok) {
      applyPreviewPayload(res.preview);
      if (feed) feed.scrollTop = prevScroll;
    }
    syncActiveQueueReviewCount();
    applyLibraryFromResponse(res);
    showToast(res.updated ? `Принято уверенных правок: ${res.updated}` : "Все уверенные правки уже приняты", "ok");
  }
}

// ---- Принять всё + Undo -------------------------------------------------

export function updateAcceptAllButton(list) {
  const btn = $("btn-accept-all");
  if (!btn) return;
  const n = (list || []).filter((c) => c.decision !== "accepted" && c.revertible !== false).length;
  btn.textContent = n > 0 ? `Принять всё (${n})` : "Всё принято";
  btn.disabled = n === 0;
}

export function applyLocalDecisions(ids, decision) {
  const pv = state.activePreview;
  if (!pv || !pv.edits) return;
  const set = new Set(ids);
  for (const c of pv.edits) {
    if (set.has(c.id)) c.decision = decision;
  }
}

export async function handleAcceptAll() {
  if (!api() || !state.activeId || state.running) return;
  const itemId = state.activeId;
  const res = await api().accept_all_pending(itemId, state.editFilter || "all", state.editQuery || "");
  if (!res || !res.ok) {
    if (res && res.message) showToast(res.message, "warn");
    return;
  }
  const prev = res.prev_decisions || {};
  const ids = Object.keys(prev);
  requestAnimationFrame(() => {
    applyLocalDecisions(ids, "accepted");
    state.bookCompareDirty = true;
    recomputePreviewPending(state.activePreview);
    renderEditsFeed();
    syncActiveQueueReviewCount();
  });
  applyLibraryFromResponse(res);
  if (!ids.length) {
    showToast("Все правки уже приняты", "ok");
    return;
  }
  showToast(`Принято ${ids.length} ${ruPlural(ids.length, "правка", "правки", "правок")}`, "ok", {
    label: "Отменить",
    onClick: async () => {
      const r = await api().restore_decisions_batch(itemId, prev);
      if (r && r.ok) {
        for (const c of (state.activePreview && state.activePreview.edits) || []) {
          if (prev[c.id]) c.decision = prev[c.id];
        }
        recomputePreviewPending(state.activePreview);
        renderEditsFeed();
        syncActiveQueueReviewCount();
        applyLibraryFromResponse(r);
      }
    },
  });
}

// ---- OTA ----------------------------------------------------------------

export async function handleGroupDecision(chapter, decision) {
  if (!api() || !state.activeId || !chapter) return;
  if (state.running) {
    showToast("Дождитесь завершения текущей обработки", "info");
    return;
  }
  const feed = $("edits-feed");
  const prevScroll = feed ? feed.scrollTop : 0;
  const res = await api().set_group_decision(state.activeId, chapter, decision);
  if (res && res.ok) {
    if (res.preview && res.preview.ok) {
      applyPreviewPayload(res.preview);
      if (feed) feed.scrollTop = prevScroll;
    }
    applyLibraryFromResponse(res);
    const actionWord = decision === "rejected" ? "Отклонено" : "Принято";
    const extra = res.skipped_non_revertible ? ` (структурных без отката: ${res.skipped_non_revertible})` : "";
    showToast(`${actionWord} в главе: ${res.updated || 0}${extra}`, "ok");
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
  const canDecide = c.revertible !== false && c.p_idx != null && Boolean(c.id);
  const disabledAttr = canDecide ? "" : 'disabled title="Эту структурную правку можно отменить только через сброс XML"';
  const chapterTxt = c.chapter || (c.kind === "metadata" ? "Данные о книге" : "Текст книги");
  const reasonTxt = c.reason || c.summary || "Правка";

  let actionsHtml = "";
  if (isRejected) {
    actionsHtml = `<button class="decision-btn is-accept" data-decision="accepted" data-edit-id="${escapeHtml(c.id || "")}" type="button" ${disabledAttr}><span>Вернуть</span></button>`;
  } else if (isPending) {
    actionsHtml = `
      <button class="decision-btn is-accept" data-decision="accepted" data-edit-id="${escapeHtml(c.id || "")}" type="button" ${disabledAttr}>${SVG_CHECK_SM}<span>Принять</span></button>
      <button class="decision-btn is-reject" data-decision="rejected" data-edit-id="${escapeHtml(c.id || "")}" type="button" ${disabledAttr}>${SVG_X_XS}<span>Отклонить</span></button>`;
  } else {
    actionsHtml = `<button class="decision-btn is-reject" data-decision="rejected" data-edit-id="${escapeHtml(c.id || "")}" type="button" ${disabledAttr}>${SVG_X_XS}<span>Отклонить</span></button>`;
  }

  const statusBadge = isPending
    ? '<span class="edit-review-pill">Проверьте</span>'
    : isRejected
    ? '<span class="edit-rejected-pill">Отклонено</span>'
    : "";

  const stateCls = isRejected ? "is-rejected" : isPending ? "is-review" : "";
  const jumpAttr = c.search_text ? `data-jump="${escapeHtml(c.search_text)}"` : "";
  const clickCls = c.search_text ? "is-clickable" : "";
  const cardTitle = c.search_text ? 'title="Нажмите, чтобы перейти к этому месту в тексте книги"' : "";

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
          <span class="diff-col-lbl">Было</span>
          <span class="diff-col-txt">${beforeBody || "—"}</span>
        </div>
        <div class="diff-col is-after">
          <span class="diff-col-lbl">${isRejected ? "Предложено (отклонено)" : isPending ? "Предлагается" : "Стало"}</span>
          <span class="diff-col-txt">${afterBody || "—"}</span>
        </div>
      </div>
    </article>`;
}

export function renderEditsFeed() {
  const feed = $("edits-feed");
  const groupBar = $("edits-group-bar");
  const toolbar = $("edits-toolbar");
  const pv = state.activePreview;
  const cards = (pv && pv.edits) ? pv.edits : [];
  const activeQ = state.queue.find((x) => x.id === state.activeId);
  const hasError = (pv && pv.status === "error") || (activeQ && activeQ.status === "error");

  if (toolbar) toolbar.classList.toggle("hidden", cards.length === 0);
  $("tab-edits-badge").textContent = String(cards.length);
  updateEditFilterCounts(cards);

  if (hasError && !cards.length) {
    groupBar.classList.add("hidden");
    const errMsg = (activeQ && activeQ.stage_detail) || "Не удалось завершить обработку файла. Откройте журнал в меню «⋯» для деталей.";
    feed.innerHTML = `
      <div class="edits-feed-inner">
        <div class="edits-error-box" role="alert">
          ${SVG_ALERT}
          <strong>Ошибка обработки книги</strong>
          <span>${escapeHtml(errMsg)}</span>
          <button class="btn btn-secondary btn-sm js-err-open-log" type="button">Открыть журнал</button>
        </div>
      </div>`;
    const logBtn = feed.querySelector(".js-err-open-log");
    if (logBtn) logBtn.addEventListener("click", () => switchTab("log"));
    return;
  }

  if (!cards.length && state.running) {
    groupBar.classList.add("hidden");
    feed.innerHTML = `<div class="edits-feed-inner">${renderEditsSkeletons()}</div>`;
    return;
  }

  if (!cards.length) {
    groupBar.classList.add("hidden");
    feed.innerHTML = `
      <div class="edits-feed-inner">
        ${pv
          ? `<div class="empty-state"><h3>Пока правок нет</h3><p>Нажмите «Запустить обработку», чтобы проанализировать и починить эту книгу.</p></div>`
          : `<div class="empty-state"><h3>Правки появятся здесь в понятном виде «Было → Стало»</h3><p>Добавьте книгу слева и нажмите «Запустить обработку», чтобы увидеть исправления без кода.</p></div>`}
      </div>`;
    return;
  }

  const fKind = state.editFilter;
  const q = state.editQuery.trim().toLowerCase();
  const filtered = cards.filter((c) => {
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

  if (!filtered.length) {
    groupBar.classList.add("hidden");
    feed.innerHTML = `
      <div class="edits-feed-inner">
        <div class="empty-state">
          <h3>По выбранному фильтру правок нет</h3>
          <p>Измените поисковый запрос или сбросьте активный фильтр категорий.</p>
          <button class="btn btn-secondary btn-sm js-reset-filters" type="button">Сбросить фильтры</button>
        </div>
      </div>`;
    const resetBtn = feed.querySelector(".js-reset-filters");
    if (resetBtn) {
      resetBtn.addEventListener("click", () => {
        state.editFilter = "all";
        state.editQuery = "";
        state.editsVisibleLimit = 50;
        $("edit-search").value = "";
        updateSearchUI();
        document.querySelectorAll("#edit-filters .filter-pill").forEach((p) => {
          p.classList.toggle("is-active", p.dataset.kind === "all");
        });
        renderEditsFeed();
      });
    }
    return;
  }

  const acceptedTotal = filtered.filter((c) => c.decision === "accepted").length;
  const pendingTotal = filtered.filter((c) => c.decision === "pending").length;
  groupBar.classList.remove("hidden");
  $("edits-summary-text").textContent = pendingTotal > 0
    ? `Принято ${acceptedTotal} из ${filtered.length} · Нужно проверить ${pendingTotal}`
    : `Принято ${acceptedTotal} из ${filtered.length}`;

  let bodyHtml = "";
  if (state.editsGrouping === "type") {
    const typeMap = new Map();
    for (const c of filtered) {
      const gKey = c.decision === "pending" ? `pending_${c.group_key || c.kind || "other"}` : (c.group_key || c.kind || "other");
      const baseLbl = c.group_label || KIND_LABELS[c.kind] || "Прочее";
      const gLabel = c.decision === "pending" ? `Проверьте: ${baseLbl}` : baseLbl;
      if (!typeMap.has(gKey)) typeMap.set(gKey, { key: gKey, label: gLabel, hasPending: c.decision === "pending", cards: [] });
      typeMap.get(gKey).cards.push(c);
    }
    const orderedGroups = Array.from(typeMap.values()).sort((a, b) => {
      if (a.hasPending !== b.hasPending) return a.hasPending ? -1 : 1;
      return b.cards.length - a.cards.length;
    });
    bodyHtml = orderedGroups.map((grp) => {
      const isCollapsed = state.collapsedTypeGroups.has(grp.key);
      const isExpandedAll = state.expandedTypeGroups.has(grp.key) || grp.hasPending;
      const shownCards = isExpandedAll ? grp.cards : grp.cards.slice(0, 3);
      const revertibleIds = grp.cards.filter((c) => c.revertible !== false && c.p_idx != null && c.id).map((c) => c.id);
      const needsAccept = grp.cards.some((c) => c.decision !== "accepted" && c.revertible !== false && c.id);
      const cardsHtml = shownCards.map(renderEditCardHtml).join("");
      const moreBtn = grp.cards.length > 3 && !grp.hasPending
        ? `<div class="type-group-foot">
            <button class="btn btn-ghost btn-xs js-toggle-type-expand" data-gkey="${escapeHtml(grp.key)}" type="button">
              ${isExpandedAll ? "Свернуть до 3 примеров" : `Показать все ${grp.cards.length}`}
            </button>
          </div>`
        : "";
      return `
        <section class="type-group ${isCollapsed ? "is-collapsed" : ""}">
          <div class="type-group-head">
            <button class="chapter-toggle type-toggle" data-gkey="${escapeHtml(grp.key)}" type="button" aria-expanded="${!isCollapsed}">
              ${SVG_CHEVRON}
              <span class="type-group-title">${escapeHtml(grp.label)} · ${grp.cards.length}</span>
            </button>
            <div class="chapter-actions">
              ${revertibleIds.length
                ? `<button class="btn btn-secondary btn-xs js-accept-type-group" data-gkey="${escapeHtml(grp.key)}" data-gids="${escapeHtml(revertibleIds.join(","))}" type="button" ${needsAccept ? "" : "disabled"}>${needsAccept ? "Принять все" : "Всё принято"}</button>`
                : ""}
            </div>
          </div>
          <div class="type-group-body">${cardsHtml}</div>
          ${moreBtn}
        </section>`;
    }).join("");
  } else {
    const visible = filtered.slice(0, state.editsVisibleLimit);
    const groupsMap = new Map();
    for (const c of visible) {
      const ch = c.chapter || (c.kind === "metadata" ? "Данные о книге" : "Без главы");
      if (!groupsMap.has(ch)) groupsMap.set(ch, []);
      groupsMap.get(ch).push(c);
    }
    const groupsHtml = Array.from(groupsMap.entries()).map(([chapter, gCards]) => {
      const isCollapsed = state.collapsedChapters.has(chapter);
      const revertibleCards = gCards.filter((c) => c.revertible !== false && c.p_idx != null);
      const hasRevertible = revertibleCards.length > 0;
      const allGroupRejected = hasRevertible && revertibleCards.every((c) => c.decision === "rejected");
      const allGroupAccepted = hasRevertible && revertibleCards.every((c) => c.decision !== "rejected");
      const cardsHtml = gCards.map(renderEditCardHtml).join("");
      const gDis = hasRevertible ? "" : 'disabled title="В этой группе нет индивидуально обратимых текстовых правок"';
      return `
      <section class="chapter-group ${isCollapsed ? "is-collapsed" : ""}">
        <div class="chapter-head">
          <button class="chapter-toggle" data-chapter="${escapeHtml(chapter)}" type="button" aria-expanded="${!isCollapsed}">
            ${SVG_CHEVRON}
            <span class="chapter-title-txt">${escapeHtml(chapter)}</span>
            <span class="chapter-cnt tabular">${gCards.length}</span>
          </button>
          <div class="chapter-actions">
            <button class="decision-btn is-accept ${allGroupAccepted ? "is-chosen" : ""}" data-group-decision="accepted" data-chapter="${escapeHtml(chapter)}" type="button" ${gDis}>Принять главу</button>
            <button class="decision-btn is-reject ${allGroupRejected ? "is-chosen" : ""}" data-group-decision="rejected" data-chapter="${escapeHtml(chapter)}" type="button" ${gDis}>Отклонить главу</button>
          </div>
        </div>
        <div class="chapter-body">${cardsHtml}</div>
      </section>`;
    }).join("");
    const remaining = filtered.length - visible.length;
    const moreHtml = remaining > 0
      ? `<div class="edits-more-bar">
          <button class="btn btn-secondary btn-sm js-more-edits" type="button">Показать ещё ${Math.min(50, remaining)}</button>
          <button class="btn btn-ghost btn-sm js-all-edits" type="button">Показать все (${filtered.length})</button>
        </div>`
      : "";
    bodyHtml = groupsHtml + moreHtml;
  }

  feed.innerHTML = `<div class="edits-feed-inner">${bodyHtml}</div>`;

  feed.querySelectorAll(".type-toggle").forEach((btn) => {
    btn.addEventListener("click", () => {
      const k = btn.dataset.gkey || "";
      const grp = btn.closest(".type-group");
      if (state.collapsedTypeGroups.has(k)) {
        state.collapsedTypeGroups.delete(k);
        if (grp) grp.classList.remove("is-collapsed");
        btn.setAttribute("aria-expanded", "true");
      } else {
        state.collapsedTypeGroups.add(k);
        if (grp) grp.classList.add("is-collapsed");
        btn.setAttribute("aria-expanded", "false");
      }
    });
  });

  feed.querySelectorAll(".js-toggle-type-expand").forEach((btn) => {
    btn.addEventListener("click", () => {
      const k = btn.dataset.gkey || "";
      const prevTop = feed.scrollTop;
      if (state.expandedTypeGroups.has(k)) state.expandedTypeGroups.delete(k);
      else state.expandedTypeGroups.add(k);
      renderEditsFeed();
      feed.scrollTop = prevTop;
    });
  });

  feed.querySelectorAll(".js-accept-type-group").forEach((btn) => {
    btn.addEventListener("click", () => {
      const ids = (btn.dataset.gids || "").split(",").filter(Boolean);
      handleFastBatch(ids);
    });
  });

  feed.querySelectorAll(".chapter-toggle:not(.type-toggle)").forEach((btn) => {
    btn.addEventListener("click", () => {
      const ch = btn.dataset.chapter || "";
      const grp = btn.closest(".chapter-group");
      if (state.collapsedChapters.has(ch)) {
        state.collapsedChapters.delete(ch);
        if (grp) grp.classList.remove("is-collapsed");
        btn.setAttribute("aria-expanded", "true");
      } else {
        state.collapsedChapters.add(ch);
        if (grp) grp.classList.add("is-collapsed");
        btn.setAttribute("aria-expanded", "false");
      }
    });
  });

  feed.querySelectorAll("[data-decision][data-edit-id]").forEach((btn) => {
    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      handleEditDecision(btn.dataset.editId, btn.dataset.decision);
    });
  });

  feed.querySelectorAll("[data-group-decision][data-chapter]").forEach((btn) => {
    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      handleGroupDecision(btn.dataset.chapter, btn.dataset.groupDecision);
    });
  });

  feed.querySelectorAll(".edit-card[data-jump]").forEach((card) => {
    card.addEventListener("click", (ev) => {
      if (ev.target && ev.target.closest("button")) return;
      const needle = card.dataset.jump || "";
      if (!needle) return;
      switchTab("reader");
      jumpToTextInBook(needle);
    });
  });

  const moreBtn = feed.querySelector(".js-more-edits");
  if (moreBtn) {
    moreBtn.addEventListener("click", () => {
      const prevTop = feed.scrollTop;
      state.editsVisibleLimit += 50;
      renderEditsFeed();
      feed.scrollTop = prevTop;
    });
  }
  const allBtn = feed.querySelector(".js-all-edits");
  if (allBtn) {
    allBtn.addEventListener("click", () => {
      const prevTop = feed.scrollTop;
      state.editsVisibleLimit = filtered.length + 1000;
      renderEditsFeed();
      feed.scrollTop = prevTop;
    });
  }
}

export function jumpToTextInBook(needle) {
  const clean = (needle || "").trim().toLowerCase();
  if (!clean) return;
  const container = state.bookMode === "compare" ? $("book-compare-grid") : $("book-reader-content");
  document.querySelectorAll("#panel-reader .live-hit").forEach((el) => el.classList.remove("live-hit"));
  const selector = state.bookMode === "compare" ? ".cmp-right[data-search]" : "[data-search], p, h1, h2, h3, h4";
  const nodes = Array.from(container.querySelectorAll(selector));
  const sub = clean.slice(0, 32);
  const hit = nodes.find((el) => {
    const ds = (el.dataset.search || el.textContent || "").toLowerCase();
    return ds.includes(sub);
  });
  if (hit) {
    hit.classList.add("live-hit");
    hit.scrollIntoView({ behavior: "smooth", block: "center" });
    setTimeout(() => hit.classList.remove("live-hit"), 2600);
  }
}

export function updateBookEditableState() {
  const editableVal = state.running ? "false" : "true";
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
  state.activeChangePos = -1;
}

export function navigateChange(delta) {
  if (state.bookMode !== "compare") setBookMode("compare");
  const grid = $("book-compare-grid");
  const rows = Array.from(grid.querySelectorAll(".cmp-row.is-changed"));
  if (!rows.length) {
    showToast("Изменений в этой книге пока нет", "info");
    return;
  }
  grid.querySelectorAll(".is-active-change").forEach((r) => r.classList.remove("is-active-change"));
  if (state.activeChangePos < 0) {
    state.activeChangePos = delta >= 0 ? 0 : rows.length - 1;
  } else {
    state.activeChangePos = (state.activeChangePos + delta + rows.length) % rows.length;
  }
  const target = rows[state.activeChangePos];
  target.classList.add("is-active-change");
  target.scrollIntoView({ behavior: "smooth", block: "center" });
  $("book-change-counter").textContent = `${state.activeChangePos + 1} / ${rows.length}`;
}

export function updateMetaSummaryLine() {
  const t = ($("meta-title") ? $("meta-title").value : "").trim();
  const f = ($("meta-first") ? $("meta-first").value : "").trim();
  const l = ($("meta-last") ? $("meta-last").value : "").trim();
  const author = [f, l].filter(Boolean).join(" ");
  let line = "О книге";
  if (t && author) line = `О книге · «${t}» — ${author}`;
  else if (t) line = `О книге · «${t}»`;
  else if (author) line = `О книге · ${author}`;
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
  if (document.activeElement !== $("meta-first")) $("meta-first").value = m.first_name || "";
  if (document.activeElement !== $("meta-last")) $("meta-last").value = m.last_name || "";
  updateMetaSummaryLine();

  // Читалка + сравнение До / После (не перерисовываем прямо во время ручного ввода в абзаце)
  const activeInCompare = $("book-compare-grid").contains(document.activeElement);
  const activeInSingle = $("book-reader-content").contains(document.activeElement);
  if (!activeInSingle || highlightText) {
    $("book-reader-content").innerHTML = pv.reader_html || "";
  }
  if (!activeInCompare || highlightText) {
    $("book-compare-grid").innerHTML = pv.compare_html || '<div class="empty-state cmp-empty-state"><h3>Нет содержимого</h3></div>';
    $("book-compare-grid").classList.toggle("only-changes", state.bookScope === "changes");
  }
  const chgCount = Number(pv.compare_changed || 0);
  $("tab-book-badge").textContent = String(chgCount);
  $("book-change-counter").textContent = `Правок: ${chgCount}`;
  state.activeChangePos = -1;
  updateBookEditableState();

  const xmlText = pv.editor_xml || "";
  const lineCount = xmlText ? xmlText.split("\n").length : 0;
  $("xml-cursor-info").textContent = `${lineCount} строк · ${xmlText.length} симв.`;

  // Валидация
  const v = pv.validation || { ok: true, message: "XML валиден" };
  $("xml-valid-badge").className = `xml-badge ${v.ok ? "is-ok" : "is-err"}`;
  $("xml-valid-badge").textContent = v.message;
  const dot = $("tab-xml-dot");
  dot.className = `xml-valid-dot ${v.ok ? "is-ok" : "is-err"}`;
  dot.textContent = v.ok ? "✓" : "!";
  dot.title = v.message || (v.ok ? "XML валиден" : "Ошибка структуры XML");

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

  // Правки Было -> Стало
  renderEditsFeed();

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
  $("xml-diff-counts").textContent = (added || removed) ? `+${added} / -${removed}` : "";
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
        tag: lvl === "error" ? "Ошибка" : lvl === "warning" ? "Внимание" : "Событие",
        text: String(e.text || ""),
        detail: String(e.detail || ""),
      };
    });
  }
  return (state.logLines || []).map((line) => {
    const p = classifyLogLine(line);
    return {
      lvl: p.lvl,
      tag: p.lvl === "error" ? "Ошибка" : p.lvl === "warning" ? "Внимание" : "Событие",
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
          <h3>${allEntries.length ? "Сообщений этого уровня нет" : "Журнал работы пуст"}</h3>
          <p>${allEntries.length ? "Выберите «Все» на панели выше." : "Здесь будут отображаться шаги обработки и подсказки без сырых ошибок."}</p>
        </div>
      </div>`;
    return;
  }
  const rowsHtml = visible.map((entry) => {
    const cls = entry.lvl === "error" ? "is-err" : entry.lvl === "warning" ? "is-warn" : "";
    const detailBlock = entry.detail
      ? `<details class="log-detail-box"><summary>Подробности</summary><pre class="log-detail-pre">${escapeHtml(entry.detail)}</pre></details>`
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
  if (tabName === "xml") {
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
    $("split-right-title").textContent = "ИЗМЕНЕНИЯ (DIFF)";
    bookPane.classList.add("hidden");
    diffPane.classList.remove("hidden");
  } else {
    left.classList.remove("hidden");
    right.classList.remove("hidden");
    handle.classList.remove("hidden");
    $("split-right-title").textContent = "ПРЕДПРОСМОТР КНИГИ";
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
