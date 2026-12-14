/* Модуль progress.js — выделен из прежнего app.js без изменения поведения (no build step). */
"use strict";

import { $, MAX_LOG_ENTRIES, SVG_CHECK_XS, SVG_PLAY, SVG_SPINNER, createEmptyProcTelemetry, resetProcTelemetry, state } from "./state.js";
import { classifyLogLine, computeBookInitials, escapeHtml, formatCostUsdShort, formatDurationHuman, formatEtaRu, formatFileSize, formatPctDisplay, formatSpacedInt, formatTimer, formatTokensCompact, formatUsageDetailedRu, formatUsageInline, pluralRu } from "./utils.js";
import { api } from "./api.js";
import { KIND_LABELS, _xmlWrapMirror, applyPreviewPayload, clearPreview, renderEditsFeed, renderLogs, renderQueue, updateBookEditableState } from "./review.js";
import { refreshCostEstimate, renderHeaderAiStatus } from "./settings.js";
import { handleUpdateEvent } from "./updater.js";
import { computeEnabledStagesFromUI, hideAlert, refreshLibraryQuiet, renderLibraryShelf, showAlert, showToast, syncActiveBookHeader, updateRunButtonLabel, updateWorkspaceVisibility } from "./main.js";

export function tickRunClock() {
  if (!state.running) return;
  const now = Date.now();
  const elapsedSec = state.runStartedAtMs > 0
    ? Math.max(0, Math.floor((now - state.runStartedAtMs) / 1000))
    : 0;
  if ($("proc-top-timer")) {
    $("proc-top-timer").textContent = formatTimer(elapsedSec);
  }
  if ($("proc-top-eta")) {
    if (state.etaAnchorSec != null) {
      const rem = state.etaAnchorSec - Math.floor((now - state.etaAnchorMs) / 1000);
      if (rem >= 5) {
        $("proc-top-eta").textContent = `Осталось: ${formatEtaRu(rem)}`;
      } else if (rem >= -8) {
        $("proc-top-eta").textContent = "Осталось: ~менее 5 сек";
      } else {
        $("proc-top-eta").textContent = "Осталось: уточняю…";
      }
    } else {
      $("proc-top-eta").textContent = `Осталось: ${state.etaText || "расчёт…"}`;
    }
  }
  scheduleProcTelemetryRender();
}

export function startRunClock() {
  if (state.clockTimer) clearInterval(state.clockTimer);
  if (!state.runStartedAtMs) state.runStartedAtMs = Date.now();
  tickRunClock();
  state.clockTimer = setInterval(tickRunClock, 1000);
}

export function stopRunClock() {
  if (state.clockTimer) {
    clearInterval(state.clockTimer);
    state.clockTimer = null;
  }
}

export function trimLogBuffers() {
  if (state.logLines.length > MAX_LOG_ENTRIES) {
    state.logLines = state.logLines.slice(-MAX_LOG_ENTRIES);
  }
  if (state.logEntries.length > MAX_LOG_ENTRIES) {
    state.logEntries = state.logEntries.slice(-MAX_LOG_ENTRIES);
  }
}

export function cancelScheduledRenders() {
  if (state.rafProcTelemetry) {
    cancelAnimationFrame(state.rafProcTelemetry);
    state.rafProcTelemetry = 0;
  }
  if (state.rafLivePreview) {
    cancelAnimationFrame(state.rafLivePreview);
    state.rafLivePreview = 0;
  }
  if (state.rafLogs) {
    cancelAnimationFrame(state.rafLogs);
    state.rafLogs = 0;
  }
}

export function scheduleProcTelemetryRender() {
  if (state.rafProcTelemetry) return;
  state.rafProcTelemetry = requestAnimationFrame(() => {
    state.rafProcTelemetry = 0;
    renderProcTelemetry();
  });
}

export function scheduleLivePreviewRender() {
  if (state.rafLivePreview) return;
  state.rafLivePreview = requestAnimationFrame(() => {
    state.rafLivePreview = 0;
    if (state.procView === "live") renderProcLivePreview();
  });
}

export function scheduleLogsRender() {
  if (state.rafLogs) return;
  state.rafLogs = requestAnimationFrame(() => {
    state.rafLogs = 0;
    state.logDirty = false;
    renderLogs();
  });
}

export function getLiveEditCounts() {
  const edits = state.activePreview && Array.isArray(state.activePreview.edits)
    ? state.activePreview.edits
    : [];
  let accepted = 0;
  let review = 0;
  for (const c of edits) {
    if (c.decision === "pending") review += 1;
    else if (c.decision !== "rejected") accepted += 1;
  }
  return { accepted, review, total: edits.length };
}

export function renderProcTelemetry() {
  const t = state.procTelemetry || createEmptyProcTelemetry();
  const dot = $("proc-live-dot");
  if (dot) {
    dot.classList.remove("is-active", "is-warn");
    if (state.running) {
      if (t.phase === "split" || t.phase === "retry") dot.classList.add("is-warn");
      else if (t.phase !== "idle") dot.classList.add("is-active");
    }
  }

  const phaseElapsedSec = t.phaseStartedAtMs > 0
    ? Math.max(0, Math.round((Date.now() - t.phaseStartedAtMs) / 1000))
    : 0;
  const reqSec = Math.max(0, Math.round(t.reqElapsedSec || 0), phaseElapsedSec);

  let phaseLine = t.phaseDetail || "Анализируем текст и разметку";
  let reqCellText = "Ожидание…";
  if (t.phase === "generating") {
    const spd = formatSpacedInt(t.tokPerSec);
    phaseLine = `Ответ: ${formatSpacedInt(t.tokens)} ток · ${spd} ток/с · ${reqSec} с`;
    reqCellText = `Генерация · ${formatSpacedInt(t.tokens)} ток · ${spd} ток/с · ${reqSec} с`;
  } else if (t.phase === "thinking") {
    const spd = formatSpacedInt(t.tokPerSec);
    phaseLine = `Обдумывает · ${formatSpacedInt(t.tokens)} ток · ${spd} ток/с · ${reqSec} с`;
    reqCellText = `Рассуждение · ${formatSpacedInt(t.tokens)} ток · ${spd} ток/с · ${reqSec} с`;
  } else if (t.phase === "prefill") {
    const base = t.phaseDetail || "Отправляю фрагмент в ИИ…";
    phaseLine = reqSec > 0 ? `${base} (${reqSec} с)` : base;
    reqCellText = reqSec > 0 ? `Prefill / ожидание · ${reqSec} с` : "Prefill / ожидание первого токена";
  } else if (t.phase === "verify") {
    const base = t.phaseDetail || "Перепроверяю спорные правки…";
    phaseLine = reqSec > 0 ? `${base} (${reqSec} с)` : base;
    reqCellText = reqSec > 0 ? `Перепроверка · ${reqSec} с` : "Вторая перепроверка";
  } else if (t.phase === "split") {
    const base = t.phaseDetail || "Дроблю сложную порцию…";
    phaseLine = reqSec > 0 ? `${base} (${reqSec} с)` : base;
    reqCellText = base;
  } else if (t.phase === "retry") {
    const base = t.phaseDetail || "Повтор запроса…";
    phaseLine = reqSec > 0 ? `${base} (${reqSec} с)` : base;
    reqCellText = base;
  }

  const batchPrefix = t.batchTotal > 0 ? `Порция ${t.batchIdx} из ${t.batchTotal} · ` : "";
  if ($("proc-sub-detail")) {
    $("proc-sub-detail").textContent = `${batchPrefix}${phaseLine}`;
  }

  if ($("proc-detail-grid")) {
    $("proc-detail-grid").classList.toggle("is-running", Boolean(state.running));
  }

  if ($("proc-det-chapter")) {
    const ch = t.chapter || (t.stageId === "proofread" ? "Основной текст" : humanStagePhrase(t.stageId));
    $("proc-det-chapter").textContent = ch || "—";
    $("proc-det-chapter").title = ch || "";
  }

  if ($("proc-det-batch")) {
    if (t.parasTotal > 0) {
      $("proc-det-batch").textContent = `${formatSpacedInt(t.parasDone)} / ${formatSpacedInt(t.parasTotal)} абз.`;
    } else {
      $("proc-det-batch").textContent = humanStagePhrase(t.stageId) || "Подготовка";
    }
  }

  if ($("proc-det-edits")) {
    const cnt = state.running
      ? { accepted: Number(t.acceptedCount || 0), review: Number(t.reviewCount || 0) }
      : getLiveEditCounts();
    if (cnt.accepted > 0 || cnt.review > 0 || t.guardRejected > 0) {
      const parts = [`<span>${formatSpacedInt(cnt.accepted)} принято</span>`];
      if (cnt.review > 0) parts.push(`<span>${formatSpacedInt(cnt.review)} спорных</span>`);
      if (t.guardRejected > 0) parts.push(`<span>${formatSpacedInt(t.guardRejected)} отсечено защитой</span>`);
      $("proc-det-edits").innerHTML = parts.join("");
      $("proc-det-edits").title = `Принято: ${cnt.accepted}; спорных: ${cnt.review}; отсечено защитой: ${t.guardRejected || 0}`;
    } else {
      $("proc-det-edits").textContent = "Пока нет";
      $("proc-det-edits").title = "";
    }
  }

  const u = t.usage;
  const liveCostEl = $("proc-live-cost");
  if (liveCostEl) {
    const inlineTxt = formatUsageInline(u);
    liveCostEl.textContent = inlineTxt;
    liveCostEl.classList.toggle("hidden", !inlineTxt);
    if (u && Number(u.total_tokens || 0) > 0) {
      liveCostEl.title = formatUsageDetailedRu(u);
    }
  }
  if ($("proc-det-cost-cell") && $("proc-det-cost")) {
    const hasTok = Boolean(u && Number(u.total_tokens || 0) > 0);
    if (hasTok) {
      $("proc-det-cost").textContent = `Вход ${formatTokensCompact(u.prompt_tokens || 0)} · Выход ${formatTokensCompact(u.completion_tokens || 0)}`;
      $("proc-det-cost").title = formatUsageDetailedRu(u);
    } else {
      $("proc-det-cost").textContent = "Ожидание…";
      $("proc-det-cost").title = "";
    }
    $("proc-det-cost-cell").classList.toggle("hidden", !state.running && !hasTok);
  }

  const lastBtn = $("proc-last-edit");
  if (lastBtn) {
    const ed = t.lastEdit;
    const edKey = ed
      ? String(ed.id || `${ed.p_idx ?? ""}|${ed.span_before || ed.before || ""}=>${ed.span_after || ed.after || ""}`)
      : "";
    if (edKey !== t.lastRenderedEditId || (!edKey && !lastBtn.classList.contains("hidden"))) {
      t.lastRenderedEditId = edKey;
      if (ed && (ed.span_before || ed.before || ed.after)) {
        const sb = String(ed.span_before || ed.before || "").replace(/\s+/g, " ").trim();
        const sa = String(ed.span_after || ed.after || "").replace(/\s+/g, " ").trim();
        const beforeBody = ed.sentence_before_html || ed.before_html || escapeHtml(sb);
        const afterBody = ed.sentence_after_html || ed.after_html || escapeHtml(sa);
        const meta = [ed.chapter, ed.reason || ed.summary].filter(Boolean).join(" · ");
        lastBtn.classList.remove("hidden");
        lastBtn.innerHTML = `
          <div class="proc-last-edit-top">
            <span class="proc-last-meta" title="${escapeHtml(meta)}"><strong>Последняя находка</strong>${meta ? ` · ${escapeHtml(meta)}` : ""}</span>
            <span class="proc-last-live-link">Лайв →</span>
          </div>
          <div class="proc-last-edit-diff">
            <span class="proc-last-before" title="${escapeHtml(sb)}">${beforeBody}</span>
            <span class="proc-last-arrow" aria-hidden="true">→</span>
            <span class="proc-last-after" title="${escapeHtml(sa)}">${afterBody}</span>
          </div>`;
      } else {
        lastBtn.classList.add("hidden");
        lastBtn.innerHTML = "";
      }
    }
  }
}

export function renderCoverTileHtml(item) {
  if (!item) return "";
  if (item.cover_url) {
    return `<img class="book-cover-thumb" src="${escapeHtml(item.cover_url)}" alt="">`;
  }
  const initials = computeBookInitials(item.book_title, item.book_author, item.name);
  const ext = String(item.ext || "").toUpperCase();
  return `
    <div class="book-cover-fallback">
      <span class="book-cover-initials">${escapeHtml(initials)}</span>
      ${ext ? `<span class="book-cover-ext-tag">${escapeHtml(ext)}</span>` : ""}
    </div>`;
}

export function humanStagePhrase(stageId) {
  const map = {
    encoding: "Исправляю кодировку и символы",
    structure: "Привожу разметку в порядок",
    metadata: "Уточняю данные о книге",
    headings: "Оформляю главы",
    ocr: "Склеиваю разорванные строки",
    proofread: "Исправляю опечатки",
    save: "Сохраняю готовую книгу",
  };
  return map[stageId] || "Обрабатываю книгу";
}

export function setProcView(view) {
  state.procView = view === "live" ? "live" : "card";
  document.querySelectorAll("#proc-view-switch [data-proc-view]").forEach((b) => {
    b.classList.toggle("is-active", b.dataset.procView === state.procView);
  });
  $("proc-card-view").classList.toggle("hidden", state.procView !== "card");
  $("proc-live-view").classList.toggle("hidden", state.procView !== "live");
  if (state.procView === "live") renderProcLivePreview();
}

export function renderProcLivePreview() {
  const pv = state.activePreview;
  const cards = (pv && pv.edits) ? pv.edits : [];
  $("proc-live-badge").textContent = String(cards.length);
  const chipsBox = $("proc-live-chips");
  const feedBox = $("proc-live-feed");
  if (!chipsBox || !feedBox) return;

  if (!cards.length) {
    chipsBox.innerHTML = '<span class="proc-live-chip">Идёт анализ книги…</span>';
    feedBox.innerHTML = `
      <div class="empty-state">
        <h3>Первые правки появятся через мгновение</h3>
        <p>Здесь в реальном времени отображаются внесённые изменения «Было → Стало».</p>
      </div>`;
    return;
  }

  const t = state.procTelemetry;
  let countEntries = [];
  if (state.running && t && t.liveGroupCounts && Object.keys(t.liveGroupCounts).length > 0) {
    countEntries = Object.entries(t.liveGroupCounts);
  } else {
    const counts = new Map();
    for (const c of cards) {
      const lbl = c.group_label || KIND_LABELS[c.kind] || "Правка";
      counts.set(lbl, (counts.get(lbl) || 0) + 1);
    }
    countEntries = Array.from(counts.entries());
  }
  chipsBox.innerHTML = countEntries
    .map(([lbl, cnt]) => `<span class="proc-live-chip tabular">${escapeHtml(lbl)}: <strong>${cnt}</strong></span>`)
    .join("");

  const recent = cards.slice(-16).reverse();
  feedBox.innerHTML = recent.map((c) => {
    const beforeBody = c.sentence_before_html || c.before_html || escapeHtml(c.before);
    const afterBody = c.sentence_after_html || c.after_html || escapeHtml(c.after);
    const isPending = c.decision === "pending" || c.confidence === "review";
    return `
      <article class="edit-card ${isPending ? "is-review" : "is-confident"}">
        <div class="edit-card-head">
          <div class="edit-card-meta">
            ${c.chapter ? `<span class="edit-chapter-tag">${escapeHtml(c.chapter)}</span>` : ""}
            <span class="edit-summary">${escapeHtml(c.reason || c.summary)}</span>
          </div>
          ${isPending ? '<span class="edit-review-pill">Проверьте</span>' : '<span class="edit-ok-pill">Применено</span>'}
        </div>
        <div class="edit-diff-grid">
          <div class="diff-col is-before"><span class="diff-col-lbl">Было</span><span class="diff-col-txt">${beforeBody || "—"}</span></div>
          <div class="diff-col is-after"><span class="diff-col-lbl">Стало</span><span class="diff-col-txt">${afterBody || "—"}</span></div>
        </div>
      </article>`;
  }).join("");
}

export function renderResultScreen() {
  const activeQ = state.queue.find((x) => x.id === state.activeId) || state.queue[0];
  const pv = state.activePreview;
  const res = state.lastRunResult || {};
  const t = res.totals || (activeQ && activeQ.stats) || {};
  const bookName = (activeQ && (activeQ.book_title || activeQ.name)) || res.bookName || "Книга";
  const cards = (pv && pv.edits) ? pv.edits : [];

  const cardTypoStruct = cards.filter((c) => ["typography", "ocr", "link", "metadata", "structure"].includes(c.kind)).length;
  const statTypoStruct = Number(t.typography_fixed || 0) + Number(t.ocr_merged || 0) + Number(t.broken_links_removed || 0) + Number(t.metadata_restored || 0);
  const typoLayout = Math.max(statTypoStruct, cardTypoStruct);
  const textPunct = Math.max(Number(t.text_corrected || 0), cards.filter((c) => c.kind === "proofread").length);
  const headingsN = Math.max(Number(t.headings_found || 0), cards.filter((c) => c.kind === "heading").length);
  const pendingReview = cards.filter((c) => c.decision === "pending").length || Number((activeQ && activeQ.pending_review_count) || 0);

  const sumCols = typoLayout + textPunct + headingsN;
  const totalEdits = sumCols > 0
    ? sumCols
    : (cards.length || Number(res.editsTotal || 0) || Number(t.paragraphs_fixed || 0));

  $("res-book-name").textContent = bookName;
  const headEl = $("res-headline");
  headEl.textContent = totalEdits > 0
    ? `Готово, исправлено ${totalEdits} ${pluralRu(totalEdits, "место", "места", "мест")}`
    : "Готово, книга проверена";
  const breakParts = [];
  if (typoLayout > 0) breakParts.push(`Типографика и разметка: ${typoLayout}`);
  if (textPunct > 0) breakParts.push(`Текст и пунктуация: ${textPunct}`);
  if (headingsN > 0) breakParts.push(`Глав: ${headingsN}`);
  headEl.title = breakParts.join(" · ");

  $("res-subline").textContent = pendingReview > 0
    ? `Ещё ${pendingReview} ${pluralRu(pendingReview, "спорное место ждёт", "спорных места ждут", "спорных мест ждут")} вашего решения`
    : (res.usedAi === false ? "Выполнена базовая очистка разметки и типографики" : "Все уверенные правки аккуратно применены к книге");

  const revBadge = $("res-review-cnt");
  revBadge.textContent = String(pendingReview);
  revBadge.classList.toggle("hidden", pendingReview === 0);

  const colDefs = [
    ["Типографика и разметка", typoLayout, false],
    ["Текст и пунктуация", textPunct, false],
    ["Найдено глав", headingsN, false],
    ["На проверку", pendingReview, true],
  ].filter(([, val]) => val > 0);

  if (!colDefs.length && totalEdits > 0) {
    colDefs.push(["Всего исправлений", totalEdits, false]);
  }
  const tilesEl = $("res-tiles");
  tilesEl.classList.toggle("hidden", colDefs.length === 0);
  tilesEl.innerHTML = colDefs.map(([lbl, val, isRev]) => {
    if (isRev) {
      return `
        <button class="res-stat-col is-review is-clickable" type="button" data-res-action="review" title="Показать спорные правки в списке">
          <span class="res-tile-val tabular">${val}</span>
          <span class="res-tile-lbl"><span class="res-warn-dot" aria-hidden="true"></span><span>${escapeHtml(lbl)}</span></span>
        </button>`;
    }
    return `
      <div class="res-stat-col">
        <span class="res-tile-val tabular">${val}</span>
        <span class="res-tile-lbl">${escapeHtml(lbl)}</span>
      </div>`;
  }).join("");

  const resUsage = res.aiUsage || (activeQ && activeQ.ai_usage) || null;
  const resRunStats = (activeQ && activeQ.run_stats) || (pv && pv.run_stats) || null;
  const elapsedSec = Number((resRunStats && resRunStats.elapsed_sec) || res.elapsedSec || 0);
  const usedAiFlag = Boolean(res.usedAi || (resRunStats && resRunStats.used_ai));
  const metaParts = [];
  if (elapsedSec > 0) {
    metaParts.push(`Обработка заняла ${formatDurationHuman(elapsedSec)}`);
  }
  if (
    usedAiFlag
    && resUsage
    && !resUsage.is_local
    && resUsage.cost_usd != null
    && Number(resUsage.cost_usd) > 0
  ) {
    const costText = formatCostUsdShort(resUsage.cost_usd, false);
    if (costText) metaParts.push(`Расход ИИ: ${costText}`);
  }
  const metaEl = $("res-meta-line");
  if (metaEl) {
    metaEl.textContent = metaParts.join(" · ");
    metaEl.classList.toggle("hidden", metaParts.length === 0);
  }

  // Мягкий перезапуск SVG-анимации галочки
  const ring = document.querySelector(".res-check-ring");
  if (ring) {
    const clone = ring.cloneNode(true);
    ring.parentNode.replaceChild(clone, ring);
  }
}

export function syncProcStepperList() {
  const box = $("proc-stepper-list");
  if (!box) return;
  const pills = Array.from(document.querySelectorAll("#stepper .step-pill"));
  const itemsHtml = [];
  pills.forEach((p, idx) => {
    if (idx > 0) {
      itemsHtml.push('<span class="proc-step-line" aria-hidden="true"></span>');
    }
    const lbl = p.querySelector(".step-text") ? p.querySelector(".step-text").textContent : "";
    const isDone = p.classList.contains("is-done");
    const cls = p.classList.contains("is-active") ? "is-active"
      : isDone ? "is-done"
      : p.classList.contains("is-skipped") ? "is-skipped" : "";
    const marker = isDone ? SVG_CHECK_XS : '<span class="proc-step-dot" aria-hidden="true"></span>';
    itemsHtml.push(`<span class="proc-step-item ${cls}">${marker}<span>${escapeHtml(lbl)}</span></span>`);
  });
  box.innerHTML = itemsHtml.join("");
}

export function resetStepper(enabledList) {
  const enabled = new Set(enabledList || ["encoding", "structure", "metadata", "headings", "ocr", "proofread", "save"]);
  document.querySelectorAll("#stepper .step-pill").forEach((pill) => {
    const sid = pill.dataset.stage;
    const glyph = pill.querySelector(".step-glyph");
    pill.classList.remove("is-active", "is-done", "is-skipped");
    if (!enabled.has(sid)) {
      pill.classList.add("is-skipped");
      if (glyph) glyph.innerHTML = "";
    } else {
      if (glyph) glyph.innerHTML = "";
    }
  });
  syncProcStepperList();
}

export function syncIdleStepper() {
  if (!state.running) {
    resetStepper(computeEnabledStagesFromUI());
  }
}

export function setStageState(stageId, st) {
  const pill = document.querySelector(`#stepper .step-pill[data-stage="${stageId}"]`);
  if (!pill) return;
  const glyph = pill.querySelector(".step-glyph");
  pill.classList.remove("is-active", "is-done", "is-skipped");
  if (st === "active") {
    pill.classList.add("is-active");
    if (glyph) glyph.innerHTML = "";
  } else if (st === "done") {
    pill.classList.add("is-done");
    if (glyph) glyph.innerHTML = SVG_CHECK_XS;
  } else if (st === "skipped") {
    pill.classList.add("is-skipped");
    if (glyph) glyph.innerHTML = "";
  } else {
    if (glyph) glyph.innerHTML = "";
  }
  syncProcStepperList();
}

export function updateCounters(t) {
  state.lastTotals = t || {};
}

export function syncRunControls() {
  const hasQueue = state.queue.length > 0;
  const runBtn = $("btn-run");
  if (runBtn) {
    runBtn.disabled = state.running || !hasQueue;
    runBtn.setAttribute("aria-disabled", String(runBtn.disabled));
  }
  const importBar = $("sidebar-import");
  if (importBar) importBar.classList.toggle("hidden", !hasQueue);
  const clearBtn = $("btn-clear-queue");
  if (clearBtn) clearBtn.disabled = state.running || !hasQueue;
  const presets = $("sidebar-presets");
  if (presets) {
    presets.classList.toggle("is-locked", state.running);
    presets.querySelectorAll("button").forEach((btn) => {
      btn.disabled = state.running;
      btn.setAttribute("aria-disabled", String(state.running));
    });
  }
  const prRow = $("proofread-mode-row");
  if (prRow) {
    prRow.classList.toggle("is-locked", state.running);
    prRow.querySelectorAll("button").forEach((btn) => {
      btn.disabled = state.running;
      btn.setAttribute("aria-disabled", String(state.running));
    });
  }
}

export function setRunningUI(isRunning) {
  state.running = isRunning;
  if (isRunning && $("run-cost-box")) $("run-cost-box").classList.add("hidden");
  if (!isRunning) refreshCostEstimate();
  syncRunControls();
  $("btn-run").classList.toggle("is-busy", isRunning);
  $("btn-stop").disabled = !isRunning;
  if ($("proc-top-eta")) $("proc-top-eta").classList.toggle("hidden", !isRunning);
  if ($("live-batch-strip")) $("live-batch-strip").classList.toggle("hidden", !isRunning);
  $("btn-run-icon").innerHTML = isRunning ? SVG_SPINNER : SVG_PLAY;
  if (isRunning) {
    $("btn-run-label").textContent = "Идёт обработка…";
    startRunClock();
  } else {
    stopRunClock();
    state.runStartedAtMs = 0;
    state.etaAnchorSec = null;
    state.etaAnchorMs = 0;
    state.etaText = "расчёт…";
    $("btn-run-fill").style.width = "0%";
    updateRunButtonLabel();
  }
  renderHeaderAiStatus();
  updateBookEditableState();
  updateWorkspaceVisibility();
  if (!isRunning) syncActiveBookHeader();
  setPollRate(isRunning ? 150 : 750);
}

// Поллинг событий от Python-движка

export function setPollRate(ms) {
  if (state.pollTimer) clearInterval(state.pollTimer);
  state.pollTimer = setInterval(pollEvents, ms);
}

export let pollingInFlight = false;

export async function pollEvents() {
  if (!api() || pollingInFlight) return;
  pollingInFlight = true;
  let events;
  try {
    events = await api().poll_events();
  } catch (_e) {
    return;
  } finally {
    pollingInFlight = false;
  }
  if (!events || !events.length) return;

  let needQueueRender = false;
  let needEditsRender = false;

  for (const ev of events) {
    if (ev.type === "update_status" || ev.type === "update_progress" || ev.type === "update_ready") {
      handleUpdateEvent(ev);
      continue;
    }
    if (ev.type === "queue_dropped") {
      state.libraryOpen = false;
      state.lastRunResult = null;
      state.workspaceForceReview = false;
      state.queue = ev.queue || state.queue;
      state.activeId = ev.active_id || state.activeId;
      needQueueRender = true;
      if (ev.preview && ev.preview.ok) applyPreviewPayload(ev.preview);
      else clearPreview(false);
      showToast(`Добавлено книг: ${ev.added}`, "ok");
    } else if (ev.type === "run_start") {
      cancelScheduledRenders();
      state.libraryOpen = false;
      hideAlert();
      state.workspaceForceReview = false;
      state.lastRunResult = null;
      state.lastPct = 0;
      state.runStartedAtMs = Date.now();
      state.etaAnchorSec = null;
      state.etaAnchorMs = 0;
      state.etaText = "расчёт…";
      state.xmlDirty = false;
      state.logDirty = false;
      if (typeof _xmlWrapMirror !== "undefined" && _xmlWrapMirror) _xmlWrapMirror.innerHTML = "";
      $("xml-editor").value = "";
      $("xml-highlight").innerHTML = "";
      $("xml-right-book").innerHTML = "";
      $("xml-right-diff").innerHTML = "";
      resetProcTelemetry(false);
      state.procTelemetry.phaseDetail = ev.use_ai ? "Подключаюсь к локальной нейросети" : "Базовая очистка и типографика";
      setRunningUI(true);
      state.queue = ev.queue || state.queue;
      needQueueRender = true;
      $("telemetry-strip").classList.remove("hidden");
      $("tel-progress-wrap").classList.remove("hidden");
      $("tel-dot").className = "tel-dot is-running";
      $("tel-title").textContent = "Подготовка…";
      $("tel-pct").textContent = "0%";
      $("tel-progress-bar").style.width = "0%";
      $("proc-top-timer").textContent = "00:00";
      $("proc-top-eta").textContent = "Осталось: расчёт…";
      $("proc-progress-bar").style.width = "0%";
      $("proc-human-phrase").textContent = "Подготовка · 0%";
      $("proc-sub-detail").textContent = ev.use_ai ? "Подключаюсь к локальной нейросети" : "Базовая очистка и типографика";
      renderProcTelemetry();
      updateCounters({});
      resetStepper(ev.enabled_stages);
      state.editsVisibleLimit = 50;
      state.collapsedChapters.clear();
      state.logLines = [];
      state.logEntries = [];
      renderLogs();
    } else if (ev.type === "file_start") {
      cancelScheduledRenders();
      const it = ev.item;
      const idx = state.queue.findIndex((x) => x.id === it.id);
      if (idx >= 0) state.queue[idx] = it;
      state.activeId = it.id;
      state.editsVisibleLimit = 50;
      state.collapsedChapters.clear();
      needQueueRender = true;
      resetProcTelemetry(Number(ev.index || 0) > 0);
      resetStepper(ev.enabled_stages);
      $("tel-title").textContent = `${it.book_title || it.name} · В работе`;
      $("proc-cover").innerHTML = renderCoverTileHtml(it);
      $("proc-book-title").textContent = it.book_title || it.name;
      $("proc-book-author").textContent = it.book_author || `${String(it.ext || "").toUpperCase()} · ${formatFileSize(it.size_bytes)}`;
      $("proc-human-phrase").textContent = "Подготовка · 0%";
      renderProcTelemetry();
      if (state.activePreview && state.activePreview.id === it.id) {
        state.activePreview.edits = [];
      } else {
        state.activePreview = { ok: true, id: it.id, edits: [], metadata: {} };
      }
      if ($("proc-live-badge")) $("proc-live-badge").textContent = "0";
      $("edits-feed").innerHTML = "";
    } else if (ev.type === "stage") {
      setStageState(ev.stage_id, ev.state);
      if (ev.state === "active") {
        const t = state.procTelemetry || (state.procTelemetry = createEmptyProcTelemetry());
        t.stageId = ev.stage_id || "";
        if (ev.stage_id !== "proofread") {
          t.batchIdx = 0;
          t.batchTotal = 0;
          t.parasDone = 0;
          t.parasTotal = 0;
          t.phase = "idle";
          t.phaseDetail = humanStagePhrase(ev.stage_id);
        }
        const phrase = humanStagePhrase(ev.stage_id);
        $("proc-human-phrase").textContent = `${phrase} · ${formatPctDisplay(t.displayPctExact, state.lastPct || 0)}`;
        $("proc-human-phrase").dataset.phrase = phrase;
        const cur = state.queue.find((x) => x.id === ev.item_id);
        $("tel-title").textContent = `${cur ? (cur.book_title || cur.name) + " · " : ""}${phrase}`;
        scheduleProcTelemetryRender();
      }
    } else if (ev.type === "batch") {
      const cur = state.queue.find((x) => x.id === ev.item_id);
      if (cur) {
        cur.stage_detail = `${ev.stage_label}: батч ${ev.batch_idx}/${ev.batch_total}`;
      }
      const t = state.procTelemetry || (state.procTelemetry = createEmptyProcTelemetry());
      t.stageId = ev.stage_id || t.stageId;
      t.stageLabel = ev.stage_label || "";
      t.batchIdx = Number(ev.batch_idx || 0);
      t.batchTotal = Number(ev.batch_total || 0);
      if (ev.paragraphs_done != null) t.parasDone = Number(ev.paragraphs_done);
      if (ev.paragraphs_in_batch != null) t.parasInBatch = Number(ev.paragraphs_in_batch);
      if (ev.paragraphs_total != null) t.parasTotal = Number(ev.paragraphs_total);
      if (ev.chapter) t.chapter = String(ev.chapter);
      t.tokens = 0;
      t.tokPerSec = 0;
      t.reqElapsedSec = 0;
      t.phase = "prefill";
      t.phaseDetail = ev.detail || "Отправляю фрагмент в ИИ…";
      t.phaseStartedAtMs = Date.now();
      if (t.stageId === "proofread" && t.batchTotal > 0) {
        const remBatches = Math.max(1, t.batchTotal - t.batchIdx + 1);
        const batchSpan = Math.min(18, Math.max(0.4, (98 - t.basePctExact) / remBatches));
        t.nextBatchPctExact = Math.min(98.5, t.basePctExact + batchSpan);
      } else {
        t.nextBatchPctExact = Math.min(99, t.basePctExact + 4);
      }
      const phrase = $("proc-human-phrase").dataset.phrase || ev.stage_label || "Обработка текста";
      $("proc-human-phrase").textContent = `${phrase} · ${formatPctDisplay(t.displayPctExact, state.lastPct || 0)}`;
      $("tel-title").textContent = `${cur ? (cur.book_title || cur.name) + " · " : ""}${phrase}`;
      $("live-batch-text").textContent = `${ev.stage_label}: ${ev.batch_idx} из ${ev.batch_total}${ev.detail ? ` — ${ev.detail}` : ""}`;
      scheduleProcTelemetryRender();
    } else if (ev.type === "batch_done") {
      const t = state.procTelemetry || (state.procTelemetry = createEmptyProcTelemetry());
      if (ev.paragraphs_done != null) t.parasDone = Number(ev.paragraphs_done);
      if (ev.paragraphs_total != null) t.parasTotal = Number(ev.paragraphs_total);
      t.tokPerSec = 0;
      t.tokens = 0;
      t.reqElapsedSec = 0;
      t.phase = "idle";
      t.phaseDetail = "Обрабатываю результаты…";
      t.phaseStartedAtMs = Date.now();
      scheduleProcTelemetryRender();
    } else if (ev.type === "ai_phase") {
      const t = state.procTelemetry || (state.procTelemetry = createEmptyProcTelemetry());
      t.phase = String(ev.phase || "prefill");
      t.phaseDetail = String(ev.detail || "");
      t.phaseStartedAtMs = Date.now();
      t.tokens = 0;
      t.tokPerSec = 0;
      t.reqElapsedSec = 0;
      scheduleProcTelemetryRender();
    } else if (ev.type === "stream") {
      const t = state.procTelemetry || (state.procTelemetry = createEmptyProcTelemetry());
      t.phase = ev.phase || (ev.thinking ? "thinking" : "generating");
      t.tokens = Number(ev.tokens || 0);
      t.tokPerSec = Number(ev.tok_per_sec || 0);
      t.reqElapsedSec = Number(ev.elapsed || 0);
      if (state.running && t.nextBatchPctExact > t.basePctExact + 0.08 && t.tokens > 0) {
        const span = Math.max(0, t.nextBatchPctExact - t.basePctExact - 0.08);
        const fracInBatch = 1 - Math.exp(-t.tokens / 350);
        const subPct = Math.min(t.nextBatchPctExact - 0.05, t.basePctExact + span * 0.85 * fracInBatch);
        if (subPct > t.displayPctExact) {
          t.displayPctExact = subPct;
          const barW = `${Math.min(100, t.displayPctExact).toFixed(1)}%`;
          $("proc-progress-bar").style.width = barW;
          $("tel-progress-bar").style.width = barW;
          const roundPct = Math.round(t.displayPctExact);
          if (roundPct > state.lastPct) {
            state.lastPct = roundPct;
            $("btn-run-fill").style.width = `${state.lastPct}%`;
            $("btn-run-label").textContent = `Обработка · ${state.lastPct}%`;
            const qRunTxt = document.querySelector(".q-status.is-running span:last-child");
            if (qRunTxt && state.lastPct > 0) qRunTxt.textContent = `Обработка · ${state.lastPct}%`;
          }
          const phrase = $("proc-human-phrase").dataset.phrase || "Обработка";
          const pctStr = formatPctDisplay(t.displayPctExact, state.lastPct);
          $("proc-human-phrase").textContent = `${phrase} · ${pctStr}`;
          $("tel-pct").textContent = pctStr;
        }
      }
      scheduleProcTelemetryRender();
    } else if (ev.type === "progress") {
      const pct = ev.pct || 0;
      const exact = ev.pct_exact != null ? Number(ev.pct_exact) : Number(pct);
      const t = state.procTelemetry || (state.procTelemetry = createEmptyProcTelemetry());
      t.basePctExact = Math.max(t.basePctExact, exact);
      t.displayPctExact = Math.max(t.displayPctExact, exact);
      state.lastPct = Math.max(state.lastPct || 0, Math.round(t.displayPctExact));
      if (t.stageId === "proofread" && t.batchTotal > 0) {
        const remBatches = Math.max(1, t.batchTotal - t.batchIdx + 1);
        const batchSpan = Math.min(18, Math.max(0.4, (98 - t.basePctExact) / remBatches));
        t.nextBatchPctExact = Math.min(98.5, t.basePctExact + batchSpan);
      }
      const barW = `${Math.min(100, t.displayPctExact).toFixed(1)}%`;
      const pctStr = formatPctDisplay(t.displayPctExact, state.lastPct);
      $("tel-progress-bar").style.width = barW;
      $("tel-pct").textContent = pctStr;
      $("proc-progress-bar").style.width = barW;
      const nowMs = Date.now();
      if (ev.elapsed_sec != null && Number.isFinite(Number(ev.elapsed_sec))) {
        const srvStartMs = nowMs - Number(ev.elapsed_sec) * 1000;
        if (!state.runStartedAtMs || Math.abs(srvStartMs - state.runStartedAtMs) > 2000) {
          state.runStartedAtMs = srvStartMs;
        }
      }
      if (ev.eta_sec != null && Number(ev.eta_sec) > 0) {
        state.etaAnchorSec = Number(ev.eta_sec);
        state.etaAnchorMs = nowMs;
        state.etaText = ev.eta_text || formatEtaRu(ev.eta_sec);
      } else {
        state.etaAnchorSec = null;
        state.etaAnchorMs = 0;
        state.etaText = ev.eta_text || "расчёт…";
      }
      tickRunClock();
      const phrase = $("proc-human-phrase").dataset.phrase || "Обработка";
      $("proc-human-phrase").textContent = `${phrase} · ${pctStr}`;
      $("btn-run-fill").style.width = `${state.lastPct}%`;
      $("btn-run-label").textContent = `Обработка · ${state.lastPct}%`;
      const qRunTxt = document.querySelector(".q-status.is-running span:last-child");
      if (qRunTxt && state.lastPct > 0) qRunTxt.textContent = `Обработка · ${state.lastPct}%`;
    } else if (ev.type === "edit") {
      if (!state.procTelemetry) state.procTelemetry = createEmptyProcTelemetry();
      const t = state.procTelemetry;
      const card = ev.card || null;
      if (card) {
        if (card.decision === "pending") t.reviewCount = Number(t.reviewCount || 0) + 1;
        else if (card.decision !== "rejected") t.acceptedCount = Number(t.acceptedCount || 0) + 1;
        const lbl = card.group_label || KIND_LABELS[card.kind] || "Правка";
        t.liveGroupCounts[lbl] = (t.liveGroupCounts[lbl] || 0) + 1;
      }
      if (ev.item_id === state.activeId) {
        if (!state.activePreview || state.activePreview.id !== ev.item_id) {
          state.activePreview = { ok: true, id: ev.item_id, edits: [], metadata: {} };
        }
        if (card) state.activePreview.edits.push(card);
        if ($("proc-live-badge")) {
          $("proc-live-badge").textContent = String(state.activePreview.edits.length);
        }
        if (!state.running) needEditsRender = true;
        if (state.procView === "live") scheduleLivePreviewRender();
      }
      t.lastEdit = card;
      scheduleProcTelemetryRender();
    } else if (ev.type === "stats") {
      updateCounters(ev.totals || {});
      const targetId = ev.item_id || (ev.item && ev.item.id);
      if (targetId) {
        const idx = state.queue.findIndex((x) => x.id === targetId);
        if (idx >= 0) {
          const curItem = state.queue[idx];
          const prevStatus = curItem.status;
          const prevPending = Number(curItem.pending_review_count || 0);
          if (ev.item && typeof ev.item === "object") {
            state.queue[idx] = {
              ...curItem,
              ...ev.item,
              cover_url: ev.item.cover_url || curItem.cover_url || "",
            };
          } else {
            if (ev.status) curItem.status = ev.status;
            if (ev.pending_review_count != null) {
              curItem.pending_review_count = Number(ev.pending_review_count || 0);
            }
          }
          const nextItem = state.queue[idx];
          if (
            nextItem.status !== prevStatus
            || Number(nextItem.pending_review_count || 0) !== prevPending
          ) {
            needQueueRender = true;
          }
        }
      }
      if (ev.item_stats && typeof ev.item_stats === "object") {
        if (!state.procTelemetry) state.procTelemetry = createEmptyProcTelemetry();
        state.procTelemetry.guardRejected = Number(ev.item_stats.guard_rejected || 0);
        scheduleProcTelemetryRender();
      }
    } else if (ev.type === "preview") {
      if (!state.running && ev.preview && ev.preview.ok && ev.item_id === state.activeId) {
        applyPreviewPayload(ev.preview, ev.highlight_text || "");
      }
    } else if (ev.type === "log") {
      state.logLines.push(ev.message);
      if (ev.entry && typeof ev.entry === "object") {
        state.logEntries.push(ev.entry);
      } else {
        const p = classifyLogLine(ev.message);
        state.logEntries.push({ level: p.lvl, text: p.msg, detail: "" });
      }
      trimLogBuffers();
      state.logDirty = true;
      if (state.activeTab === "log" && !state.running) {
        scheduleLogsRender();
      }
    } else if (ev.type === "log_entry") {
      if (ev.entry && typeof ev.entry === "object") {
        const e = ev.entry;
        const tail = state.logEntries.length ? state.logEntries[state.logEntries.length - 1] : null;
        if (tail && tail.text === e.text && !tail.detail && e.detail) {
          tail.detail = e.detail;
        } else if (!tail || tail.text !== e.text || tail.detail !== e.detail) {
          state.logEntries.push(e);
          trimLogBuffers();
        }
        state.logDirty = true;
        if (state.activeTab === "log" && !state.running) {
          scheduleLogsRender();
        }
      }
    } else if (ev.type === "usage") {
      if (!state.procTelemetry) state.procTelemetry = createEmptyProcTelemetry();
      state.procTelemetry.usage = {
        prompt_tokens: Number(ev.prompt_tokens || 0),
        completion_tokens: Number(ev.completion_tokens || 0),
        cached_tokens: Number(ev.cached_tokens || 0),
        reasoning_tokens: Number(ev.reasoning_tokens || 0),
        total_tokens: Number(ev.total_tokens || 0),
        cost_usd: ev.cost_usd,
        is_local: Boolean(ev.is_local),
        estimated: Boolean(ev.estimated),
        input_per_1m: ev.input_per_1m,
        output_per_1m: ev.output_per_1m,
      };
      scheduleProcTelemetryRender();
    } else if (ev.type === "ai_degraded") {
      showAlert(`ИИ отключился: ${ev.message}. Обработка завершена базовым методом.`, true);
    } else if (ev.type === "file_done") {
      const it = ev.item;
      const idx = state.queue.findIndex((x) => x.id === it.id);
      if (idx >= 0) state.queue[idx] = it;
      needQueueRender = true;
      updateCounters(ev.totals || {});
      if (ev.preview && ev.preview.ok && it.id === state.activeId) {
        applyPreviewPayload(ev.preview);
        needEditsRender = false;
      }
      if (Array.isArray(ev.library)) {
        state.library = ev.library;
        renderLibraryShelf();
      }
    } else if (ev.type === "run_done") {
      if (ev.elapsed_sec != null && $("proc-top-timer")) {
        $("proc-top-timer").textContent = formatTimer(ev.elapsed_sec);
      }
      const pctNow = Math.max(0, Math.min(100, Number(ev.pct != null ? ev.pct : state.lastPct || 0)));
      if (!ev.stopped) {
        document.querySelectorAll("#stepper .step-pill.is-active").forEach((pill) => {
          if (pill.dataset.stage) setStageState(pill.dataset.stage, "done");
        });
        setStageState("save", "done");
        const aq = state.queue.find((x) => x.id === state.activeId) || state.queue[0];
        state.lastRunResult = {
          totals: ev.totals || {},
          usedAi: Boolean(ev.used_ai),
          providerId: ev.provider_id || "",
          model: ev.model || "",
          elapsedSec: Number(ev.elapsed_sec || 0),
          aiUsage: ev.ai_usage || (state.procTelemetry && state.procTelemetry.usage) || null,
          bookName: aq ? (aq.book_title || aq.name) : "Книга",
          editsTotal: state.activePreview ? (state.activePreview.edits || []).length : 0,
          itemId: aq ? aq.id : state.activeId,
        };
        state.workspaceForceReview = false;
      } else {
        state.lastRunResult = null;
        state.workspaceForceReview = true;
      }
      setRunningUI(false);
      cancelScheduledRenders();
      if (state.procTelemetry) {
        state.procTelemetry.phase = "idle";
        state.procTelemetry.tokPerSec = 0;
        renderProcTelemetry();
      }
      if (state.logDirty && state.activeTab === "log") {
        state.logDirty = false;
        renderLogs();
      }
      $("tel-dot").className = `tel-dot ${ev.stopped ? "is-stopped" : "is-done"}`;
      $("tel-progress-bar").style.width = ev.stopped ? `${pctNow}%` : "100%";
      $("tel-pct").textContent = ev.stopped ? `${pctNow}%` : "100%";
      $("tel-title").textContent = ev.stopped
        ? `Приостановлено на ${pctNow}%`
        : (ev.used_ai ? "Готово (обработано с ИИ)" : "Готово (базовая очистка)");

      const t = ev.totals || {};
      const totalN = (t.paragraphs_fixed || 0) + (t.headings_found || 0) + (t.ocr_merged || 0) + (t.broken_links_removed || 0);
      const openFolderItemId = state.activeId || (state.queue[0] && state.queue[0].id);
      const folderAction = openFolderItemId
        ? { label: "Открыть папку", onClick: () => api() && api().open_item_folder(openFolderItemId) }
        : null;
      if (ev.stopped) {
        showToast(`Приостановлено на ${pctNow}%`, "warn");
      } else if (ev.requested_ai && !ev.used_ai) {
        showAlert(`Книга обработана без ИИ (только базовая очистка структуры).`, true);
        showToast(`Готово без ИИ · исправлено ${totalN}`, "warn", folderAction);
      } else {
        showToast(`Готово · исправлено ${totalN}`, "ok", folderAction);
      }
      if (Array.isArray(ev.library)) {
        state.library = ev.library;
        renderLibraryShelf();
      } else {
        refreshLibraryQuiet();
      }
      updateWorkspaceVisibility();
      syncActiveBookHeader();
    }
  }

  if (needQueueRender) renderQueue();
  if (needEditsRender) renderEditsFeed();
}
