/* Модуль progress.js — выделен из прежнего app.js без изменения поведения (no build step). */
"use strict";

import { updateQueueRunningPct } from "./status.js";
import { $, MAX_LOG_ENTRIES, SVG_CHECK_XS, SVG_PLAY, SVG_SPINNER, createEmptyProcTelemetry, resetProcTelemetry, state } from "./state.js";
import { aiBannerParts, aiOutcomeTitle, itemAiOutcome } from "./aioutcome.js";
import { STAGE_ORDER, classifyLogLine, computeBookInitials, coverTone, typoCoverInner, escapeHtml, formatCostUsdShort, formatDurationHuman, formatEtaRu, formatFileSize, formatPctDisplay, formatSpacedInt, formatTimer, formatTokensCompact, formatUsageDetailedRu, formatUsageInline, normalizeAuthorDisplay, pluralRu, resolveDoneStageStates } from "./utils.js";
import { api } from "./api.js";
import { handleQueueAuditEvent } from "./batchpassport.js";
import { KIND_LABELS, _xmlWrapMirror, appendQueueItems, applyPreviewPayload, clearPreview, patchQueueItemMeta, renderEditsFeed, renderLogs, renderQueue, updateBookEditableState } from "./review.js";
import { refreshCostEstimate, renderHeaderAiStatus, renderParallelEffective } from "./settings.js";
import { handleUpdateEvent, updateBusy, updateUi } from "./updater.js";
import { computeEnabledStagesFromUI, finishImportBatch, hideAlert, refreshLibraryQuiet, renderImportReport, renderLibraryShelf, renderRunningReturnPill, showAlert, showImportReport, showToast, startImportBatch, syncActiveBookHeader, updateImportBatch, updateRunButtonLabel, updateWorkspaceVisibility } from "./main.js";
import { TERMS } from "./messages.js";
import { t as tr, tp } from "./i18n.js";
import { currentRunEta, currentRunPct, renderRunPill } from "./runpopover.js";
import { isRateLimitDetail, monotonicPct } from "./queueprogress.js";

/** Кнопка «Обработка · N%» внизу — ОБЩИЙ процент запуска; процент книги остаётся в её карточке и строке очереди. */
export function applyRunButtonPct() {
  if (!state.running) return;
  const pct = currentRunPct();
  if ($("btn-run-fill")) $("btn-run-fill").style.width = `${pct}%`;
  const label = $("btn-run-label");
  if (label && !state.queue.some((x) => x && state.checkedQueueIds.has(x.id) && x.status !== "running" && !x.in_current_run)) {
    label.textContent = pct > 0 ? tr("proc.runPctBtn", { pct }) : tr("sidebar.runningLabel");
  }
  renderRunPill();
}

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
    const eta = currentRunEta();
    const srvRem = state.etaAnchorSec != null ? state.etaAnchorSec - Math.floor((now - state.etaAnchorMs) / 1000) : null;
    if (eta.kind === "value" && eta.source === "server") {
      $("proc-top-eta").textContent = tr("proc.etaWithVal", { val: formatEtaRu(eta.sec) });
    } else if (srvRem != null && srvRem >= -8 && srvRem < 5) {
      $("proc-top-eta").textContent = TERMS.etaAlmostDone;
    } else if (eta.kind === "value" && eta.sec <= 0) {
      $("proc-top-eta").textContent = TERMS.etaAlmostDone;
    } else if (eta.kind === "value") {
      // Серверной оценки нет (она появляется после первой порции) — считаем по скорости, чтобы не висеть на «уточняю…».
      $("proc-top-eta").textContent = tr("proc.etaApprox", { val: formatEtaRu(eta.sec) });
    } else if (eta.kind === "paused") {
      $("proc-top-eta").textContent = tr("proc.etaPaused");
    } else {
      $("proc-top-eta").textContent = tr("proc.etaWithVal", { val: tr("proc.etaCalc") });
    }
    renderRunPill();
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

function resetPreviewEditCaches(preview) {
  if (!preview || typeof preview !== "object") return;
  preview._editKeySet = null;
  preview._editKeyIndex = null;
  preview._editCountsCache = null;
  preview._editGroupCache = null;
}

function ensureEditKeySet(preview) {
  if (!preview || typeof preview !== "object") return new Set();
  if (preview._editKeySet instanceof Set) return preview._editKeySet;
  const set = new Set();
  const edits = Array.isArray(preview.edits) ? preview.edits : [];
  for (const c of edits) {
    const k = editStableKey(c);
    if (k) set.add(k);
  }
  preview._editKeySet = set;
  return set;
}

function ensureEditKeyIndex(preview) {
  if (!preview || typeof preview !== "object") return new Map();
  if (preview._editKeyIndex instanceof Map) return preview._editKeyIndex;
  const map = new Map();
  const edits = Array.isArray(preview.edits) ? preview.edits : [];
  for (let i = 0; i < edits.length; i += 1) {
    const k = editStableKey(edits[i]);
    if (k && !map.has(k)) map.set(k, i);
  }
  preview._editKeyIndex = map;
  return map;
}

function getPreviewEditCounts(preview) {
  const pv = preview && typeof preview === "object" ? preview : null;
  const edits = pv && Array.isArray(pv.edits) ? pv.edits : [];
  const pendingSig = pv && pv.pending_review_count != null ? Number(pv.pending_review_count) : null;
  const cache = pv && pv._editCountsCache ? pv._editCountsCache : null;
  if (cache && cache.editsRef === edits && cache.total === edits.length && cache.pendingSig === pendingSig) {
    return cache;
  }
  let accepted = 0;
  let review = 0;
  for (const c of edits) {
    if (c.decision === "pending") review += 1;
    else if (c.decision !== "rejected") accepted += 1;
  }
  const next = { accepted, review, total: edits.length, editsRef: edits, pendingSig };
  if (pv) pv._editCountsCache = next;
  return next;
}

function getPreviewGroupCounts(preview) {
  const pv = preview && typeof preview === "object" ? preview : null;
  const edits = pv && Array.isArray(pv.edits) ? pv.edits : [];
  const cache = pv && pv._editGroupCache ? pv._editGroupCache : null;
  if (cache && cache.editsRef === edits && cache.total === edits.length) {
    return cache.entries;
  }
  const counts = new Map();
  for (const c of edits) {
    const lbl = c.group_label || KIND_LABELS[c.kind] || tr("rev.kindEdit");
    counts.set(lbl, (counts.get(lbl) || 0) + 1);
  }
  const entries = Array.from(counts.entries());
  if (pv) pv._editGroupCache = { editsRef: edits, total: edits.length, entries };
  return entries;
}

export function getLiveEditCounts() {
  const t = state.procTelemetry;
  if (state.running && t) {
    const edits = state.activePreview && Array.isArray(state.activePreview.edits)
      ? state.activePreview.edits
      : [];
    return {
      accepted: Number(t.acceptedCount || 0),
      review: Number(t.reviewCount || 0),
      total: edits.length,
    };
  }
  const c = getPreviewEditCounts(state.activePreview);
  return { accepted: c.accepted, review: c.review, total: c.total };
}

export function switchProcessingViewToItem(itemId) {
  if (!itemId) return;
  if (!state.procTelemetryById) state.procTelemetryById = Object.create(null);
  if (!state.runPreviewsById) state.runPreviewsById = Object.create(null);
  if (state.runItemId && state.procTelemetry) {
    state.procTelemetryById[state.runItemId] = state.procTelemetry;
  }
  if (state.runItemId && state.runPreview) {
    state.runPreviewsById[state.runItemId] = state.runPreview;
  }
  state.runItemId = itemId;
  const it = state.queue.find((x) => x.id === itemId) || null;
  let nextTel = state.procTelemetryById[itemId];
  if (!nextTel) {
    nextTel = createEmptyProcTelemetry();
    if (it && it.ai_usage) nextTel.usage = it.ai_usage;
    state.procTelemetryById[itemId] = nextTel;
  }
  state.procTelemetry = nextTel;
  let nextPv = state.runPreviewsById[itemId];
  if (!nextPv) {
    nextPv = { ok: true, id: itemId, edits: [], metadata: {} };
    state.runPreviewsById[itemId] = nextPv;
  }
  state.runPreview = nextPv;
  state.activePreview = nextPv;
  if (it) {
    const pct = Math.max(0, Math.min(100, Math.round(Number(it.item_pct ?? it.progress_pct ?? nextTel.displayPctExact ?? 0) || 0)));
    state.lastPct = pct;
    const barW = `${Math.min(100, nextTel.displayPctExact || pct).toFixed(1)}%`;
    if ($("proc-cover")) $("proc-cover").innerHTML = renderCoverTileHtml(it);
    if ($("proc-book-title")) $("proc-book-title").textContent = it.book_title || it.name || tr("proc.workingTitle");
    if ($("proc-book-author")) $("proc-book-author").textContent = normalizeAuthorDisplay(it.book_author_display || it.author_display || it.book_author);
    if ($("proc-progress-bar")) $("proc-progress-bar").style.width = barW;
    if ($("tel-progress-bar")) $("tel-progress-bar").style.width = barW;
    if ($("tel-pct")) $("tel-pct").textContent = `${pct}%`;
    if ($("tel-title")) $("tel-title").textContent = tr("proc.telWorking", { title: it.book_title || it.name });
    const phrase = humanStagePhrase(nextTel.stageId);
    if ($("proc-human-phrase")) {
      $("proc-human-phrase").dataset.phrase = phrase;
      $("proc-human-phrase").textContent = `${phrase} · ${pct}%`;
    }
  }
  if ($("proc-live-badge")) {
    $("proc-live-badge").textContent = String(Array.isArray(nextPv.edits) ? nextPv.edits.length : 0);
  }
  renderProcTelemetry();
  if (state.procView === "live") renderProcLivePreview();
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

  let phaseLine = t.phaseDetail || tr("proc.phaseAnalyzing");
  let reqCellText = tr("proc.reqWaiting");
  if (t.phase === "generating") {
    const spd = formatSpacedInt(t.tokPerSec);
    phaseLine = tr("proc.phaseAnswer", { tokens: formatSpacedInt(t.tokens), speed: spd, sec: reqSec });
    reqCellText = tr("proc.reqGen", { tokens: formatSpacedInt(t.tokens), speed: spd, sec: reqSec });
  } else if (t.phase === "thinking") {
    const spd = formatSpacedInt(t.tokPerSec);
    phaseLine = tr("proc.phaseThink", { tokens: formatSpacedInt(t.tokens), speed: spd, sec: reqSec });
    reqCellText = tr("proc.reqThink", { tokens: formatSpacedInt(t.tokens), speed: spd, sec: reqSec });
  } else if (t.phase === "prefill") {
    const base = t.phaseDetail || tr("proc.phaseSending");
    phaseLine = reqSec > 0 ? tr("proc.phaseSec", { base, sec: reqSec }) : base;
    reqCellText = reqSec > 0 ? tr("proc.reqWaitFirstTokSec", { sec: reqSec }) : tr("proc.reqWaitFirstTok");
  } else if (t.phase === "verify") {
    const base = t.phaseDetail || tr("proc.phaseVerify");
    phaseLine = reqSec > 0 ? tr("proc.phaseSec", { base, sec: reqSec }) : base;
    reqCellText = reqSec > 0 ? tr("proc.reqVerifySec", { sec: reqSec }) : tr("proc.reqVerify");
  } else if (t.phase === "split") {
    const base = t.phaseDetail || tr("proc.phaseSplit");
    phaseLine = reqSec > 0 ? tr("proc.phaseSec", { base, sec: reqSec }) : base;
    reqCellText = base;
  } else if (t.phase === "retry") {
    const base = t.phaseDetail || tr("proc.phaseRetry");
    phaseLine = reqSec > 0 ? tr("proc.phaseSec", { base, sec: reqSec }) : base;
    reqCellText = base;
  }

  const batchPrefix = t.batchTotal > 0 ? tr("proc.batchPrefix", { idx: t.batchIdx, total: t.batchTotal }) : "";
  if ($("proc-sub-detail")) {
    $("proc-sub-detail").textContent = `${batchPrefix}${phaseLine}`;
    $("proc-sub-detail").title = `${batchPrefix}${phaseLine}`;
  }

  if ($("proc-detail-grid")) {
    $("proc-detail-grid").classList.toggle("is-running", Boolean(state.running));
  }

  if ($("proc-det-chapter")) {
    const scopeRaw = t.scopeLabel != null ? String(t.scopeLabel).trim() : "";
    const chapterRaw = t.chapter != null ? String(t.chapter).trim() : "";
    const ch = scopeRaw
      || chapterRaw
      || (t.stageId === "proofread" ? tr("proc.mainText") : tr("proc.wholeBook"));
    $("proc-det-chapter").textContent = ch || "—";
    $("proc-det-chapter").title = ch || "";
  }

  if ($("proc-det-batch")) {
    const numOr = (value, fallback) => {
      if (value === null || value === undefined || value === "") return fallback;
      const n = Number(value);
      return Number.isFinite(n) ? n : fallback;
    };
    const itemsDone = numOr(t.itemsDone, numOr(t.parasDone, 0));
    const itemsInBatch = numOr(t.itemsInBatch, numOr(t.parasInBatch, 0));
    const itemsTotal = numOr(t.itemsTotal, numOr(t.parasTotal, 0));
    const itemUnit = String(t.itemUnit || (t.stageId === "proofread" ? tr("proc.paraUnit") : "")).trim();
    let batchText = "—";
    if (itemsTotal > 0) {
      const doneTxt = formatSpacedInt(Math.max(0, Math.min(itemsDone, itemsTotal)));
      const totalTxt = formatSpacedInt(itemsTotal);
      if (t.stageId === "proofread" || itemUnit === "абз." || itemUnit === tr("proc.paraUnit")) {
        batchText = `${doneTxt} / ${totalTxt} ${itemUnit || tr("proc.paraUnit")}`;
      } else if (itemUnit === "кандидатов") {
        batchText = itemsDone > 0
          ? tr("proc.checkedProgress", { done: doneTxt, total: totalTxt, unit: ` ${itemUnit}` })
          : tr("proc.candidatesCount", { total: totalTxt });
      } else {
        batchText = tr("proc.checkedProgress", { done: doneTxt, total: totalTxt, unit: itemUnit ? ` ${itemUnit}` : "" });
      }
    } else if (Number(t.batchTotal || 0) > 0) {
      batchText = tr("proc.batchOfTotal", { idx: Number(t.batchIdx || 0), total: Number(t.batchTotal || 0) });
    } else if (itemsInBatch > 0) {
      batchText = `${formatSpacedInt(itemsInBatch)}${itemUnit ? ` ${itemUnit}` : ""}`;
    } else if (itemsDone > 0) {
      batchText = `${formatSpacedInt(itemsDone)}${itemUnit ? ` ${itemUnit}` : ""}`;
    }
    $("proc-det-batch").textContent = batchText;
  }

  if ($("proc-det-edits")) {
    const cnt = state.running
      ? { accepted: Number(t.acceptedCount || 0), review: Number(t.reviewCount || 0) }
      : getLiveEditCounts();
    if (cnt.accepted > 0 || cnt.review > 0 || t.guardRejected > 0) {
      const parts = [`<span>${escapeHtml(tr("proc.detAccepted", { count: formatSpacedInt(cnt.accepted) }))}</span>`];
      if (cnt.review > 0) parts.push(`<span>${escapeHtml(tr("proc.detReview", { count: formatSpacedInt(cnt.review) }))}</span>`);
      if (t.guardRejected > 0) parts.push(`<span>${escapeHtml(tr("proc.detGuard", { count: formatSpacedInt(t.guardRejected) }))}</span>`);
      $("proc-det-edits").innerHTML = parts.join("");
      $("proc-det-edits").title = tr("proc.detEditsTitle", { acc: cnt.accepted, rev: cnt.review, guard: t.guardRejected || 0 });
    } else {
      $("proc-det-edits").textContent = tr("proc.detEditsNone");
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
      $("proc-det-cost").textContent = tr("proc.detTokensVal", { inTok: formatTokensCompact(u.prompt_tokens || 0), outTok: formatTokensCompact(u.completion_tokens || 0) });
      $("proc-det-cost").title = formatUsageDetailedRu(u);
    } else {
      $("proc-det-cost").textContent = tr("proc.reqWaiting");
      $("proc-det-cost").title = "";
    }
    $("proc-det-cost-cell").classList.toggle("hidden", !state.running && !hasTok);
  }
  if ($("proc-det-usd-cell") && $("proc-det-usd")) {
    const hasUsd = Boolean(u && u.cost_usd != null);
    const hasTok = Boolean(u && Number(u.total_tokens || 0) > 0);
    if (u && u.is_local) {
      $("proc-det-usd").textContent = tr("proc.detUsdLocal");
      $("proc-det-usd").title = tr("proc.detUsdLocalTitle");
    } else if (hasUsd) {
      $("proc-det-usd").textContent = formatCostUsdShort(u.cost_usd, false);
      $("proc-det-usd").title = formatUsageDetailedRu(u);
    } else if (hasTok) {
      $("proc-det-usd").textContent = "$0.0000";
      $("proc-det-usd").title = formatUsageDetailedRu(u);
    } else {
      $("proc-det-usd").textContent = tr("proc.reqWaiting");
      $("proc-det-usd").title = "";
    }
  }

  const lastBtn = $("proc-last-edit");
  if (lastBtn) {
    const ed = t.lastEdit;
    const edKey = ed
      ? String(ed.id || `${ed.p_idx ?? ""}|${ed.span_before || ed.before || ""}=>${ed.span_after || ed.after || ""}`)
      : "";
    if (edKey !== t.lastRenderedEditId || (!edKey && !lastBtn.classList.contains("hidden"))) {
      t.lastRenderedEditId = edKey;
      if (ed && (
        ed.sentence_before_html
        || ed.sentence_after_html
        || ed.sentence_before
        || ed.sentence_after
        || ed.span_before
        || ed.before
        || ed.after
      )) {
        const sbRaw = ed.sentence_before || ed.before || ed.span_before || "";
        const saRaw = ed.sentence_after || ed.after || ed.span_after || "";
        const sb = String(sbRaw).replace(/\s+/g, " ").trim();
        const sa = String(saRaw).replace(/\s+/g, " ").trim();
        let beforeBody = ed.sentence_before_html || escapeHtml(sb);
        let afterBody = ed.sentence_after_html || escapeHtml(sa);
        if (Math.max(sb.length, sa.length) > 64) {
          let p = 0;
          const minLen = Math.min(sb.length, sa.length);
          while (p < minLen && sb[p] === sa[p]) p += 1;
          let s = 0;
          while (s < (minLen - p) && sb[sb.length - 1 - s] === sa[sa.length - 1 - s]) s += 1;
          const ctx = 26;
          const start = Math.max(0, p - ctx);
          const endB = Math.min(sb.length, sb.length - s + ctx);
          const endA = Math.min(sa.length, sa.length - s + ctx);
          const clipB = `${start > 0 ? "…" : ""}${sb.slice(start, endB)}${endB < sb.length ? "…" : ""}`;
          const clipA = `${start > 0 ? "…" : ""}${sa.slice(start, endA)}${endA < sa.length ? "…" : ""}`;
          beforeBody = escapeHtml(clipB);
          afterBody = escapeHtml(clipA);
        }
        const meta = [ed.chapter, ed.reason || ed.summary].filter(Boolean).join(" · ");
        lastBtn.classList.remove("hidden");
        lastBtn.innerHTML = `
          <div class="proc-last-edit-top">
            <span class="proc-last-meta" title="${escapeHtml(meta)}"><strong>${escapeHtml(tr("proc.lastEditTitle"))}</strong>${meta ? ` · ${escapeHtml(meta)}` : ""}</span>
            <span class="proc-last-live-link">${escapeHtml(tr("proc.lastEditLink"))}</span>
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
  renderRunningReturnPill();
}

export function renderCoverTileHtml(item, opts = {}) {
  if (!item) return "";
  if (item.cover_url) {
    return `<img class="book-cover-thumb" src="${escapeHtml(item.cover_url)}" alt="">`;
  }
  const initials = computeBookInitials(item.book_title, item.book_author, item.name);
  const ext = String(item.ext || "").replace(/^\./, "").toUpperCase();
  return `<div class="typo-cover" data-tone="${coverTone(item.book_title, item.name)}">${typoCoverInner({
    title: item.book_title || item.name,
    author: item.book_author,
    initials,
    mark: ext && opts.ext !== false ? ext : "",
  })}</div>`;
}

export function humanStagePhrase(stageId) {
  const map = {
    encoding: tr("proc.stagePhraseEncoding"),
    structure: tr("proc.stagePhraseStructure"),
    metadata: tr("proc.stagePhraseMetadata"),
    headings: tr("proc.stagePhraseHeadings"),
    ocr: tr("proc.stagePhraseOcr"),
    proofread: tr("proc.stagePhraseProofread"),
    save: tr("proc.stagePhraseSave"),
  };
  return map[stageId] || tr("proc.stagePhraseDefault");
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
    chipsBox.innerHTML = `<span class="proc-live-chip">${escapeHtml(tr("proc.liveAnalyzing"))}</span>`;
    feedBox.innerHTML = `
      <div class="empty-state">
        <h3>${escapeHtml(tr("proc.liveEmptyTitle"))}</h3>
        <p>${escapeHtml(tr("proc.liveEmptyDesc"))}</p>
      </div>`;
    return;
  }

  const t = state.procTelemetry;
  let countEntries = [];
  if (state.running && t && t.liveGroupCounts && Object.keys(t.liveGroupCounts).length > 0) {
    countEntries = Object.entries(t.liveGroupCounts);
  } else {
    countEntries = getPreviewGroupCounts(pv);
  }
  chipsBox.innerHTML = countEntries
    .map(([lbl, cnt]) => `<span class="proc-live-chip tabular">${escapeHtml(lbl)}: <strong>${cnt}</strong></span>`)
    .join("");

  const recent = cards.slice(-16).reverse();
  feedBox.innerHTML = recent.map((c) => {
    const beforeBody = c.sentence_before_html || escapeHtml(String(c.sentence_before || c.before || ""));
    const afterBody = c.sentence_after_html || escapeHtml(String(c.sentence_after || c.after || ""));
    const isPending = c.decision === "pending" || c.confidence === "review";
    return `
      <article class="edit-card ${isPending ? "is-review" : "is-confident"}">
        <div class="edit-card-head">
          <div class="edit-card-meta">
            ${c.chapter ? `<span class="edit-chapter-tag">${escapeHtml(c.chapter)}</span>` : ""}
            <span class="edit-summary">${escapeHtml(c.reason || c.summary)}</span>
          </div>
          ${isPending ? `<span class="edit-review-pill">${escapeHtml(tr("rev.pending"))}</span>` : `<span class="edit-ok-pill">${escapeHtml(tr("proc.liveBadgeApplied"))}</span>`}
        </div>
        <div class="edit-diff-grid">
          <div class="diff-col is-before"><span class="diff-col-lbl">${escapeHtml(tr("rev.diffBefore"))}</span><span class="diff-col-txt">${beforeBody || "—"}</span></div>
          <div class="diff-col is-after"><span class="diff-col-lbl">${escapeHtml(tr("rev.diffAfter"))}</span><span class="diff-col-txt">${afterBody || "—"}</span></div>
        </div>
      </article>`;
  }).join("");
}

export function renderResultScreen() {
  const activeQ = state.queue.find((x) => x.id === state.activeId) || state.queue[0];
  const pv = state.activePreview;
  const res = state.lastRunResult || {};
  const t = res.totals || (activeQ && activeQ.stats) || {};
  const bookName = (activeQ && (activeQ.book_title || activeQ.name)) || res.bookName || tr("bstat.bookFallback");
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
  const failed = Boolean(activeQ && activeQ.status === "error");
  const canRetrySave = Boolean(failed && activeQ && activeQ.can_retry_save);
  const card = document.querySelector("#workspace-result .result-card");
  if (card) card.classList.toggle("is-error", failed);
  $("btn-res-folder")?.classList.toggle("hidden", !activeQ?.finalized || failed);
  const logsBtn = $("btn-res-logs");
  if (logsBtn) logsBtn.classList.toggle("hidden", !failed);
  const retrySaveBtn = $("btn-res-retry-save");
  if (retrySaveBtn) retrySaveBtn.classList.toggle("hidden", !canRetrySave);
  const retryBtn = $("btn-res-retry");
  if (retryBtn) {
    retryBtn.classList.toggle("hidden", !failed);
    retryBtn.classList.toggle("btn-primary", !canRetrySave);
    retryBtn.classList.toggle("btn-secondary", canRetrySave);
    if (failed) {
      const hasCkpt = Boolean(activeQ && activeQ.has_checkpoint);
      const ckptPct = activeQ && activeQ.checkpoint_pct != null ? Math.round(Number(activeQ.checkpoint_pct) || 0) : 0;
      retryBtn.textContent = hasCkpt
        ? (ckptPct > 0 ? tr("res.resumeFromPct", { pct: ckptPct }) : tr("rev.resumeBtn"))
        : tr("res.retry");
    }
  }
  const openBookBtn = $("btn-res-open-book");
  if (openBookBtn) openBookBtn.classList.toggle("hidden", failed);
  const reviewBtn = $("btn-res-review");
  if (reviewBtn) {
    const hasDraft = Boolean(cards.length > 0 || (pv && pv.editor_xml));
    reviewBtn.classList.toggle("hidden", failed && !hasDraft);
  }
  const errBox = $("res-error-box");
  if (errBox) errBox.classList.toggle("hidden", !failed);
  if (failed) {
    $("res-headline").textContent = canRetrySave ? tr("res.saveFailedHeadline") : tr("res.headlineError");
    $("res-headline").title = "";
    const reason = String((activeQ && (activeQ.stage_detail || activeQ.status_label)) || "").trim();
    const st = (activeQ && activeQ.stats) || {};
    const errDetail = String(st.error_detail || "").trim();
    const xsdErrors = Array.isArray(st.xsd_errors) ? st.xsd_errors : [];
    const xsdReport = String(st.xsd_report_path || "").trim();
    const invalidPath = String(st.invalid_path || "").trim();
    $("res-subline").textContent = reason && reason !== "Ошибка" && reason !== tr("log.tagError")
      ? reason
      : tr("res.errDefaultSubline");
    if (errBox) {
      const sumEl = $("res-error-summary");
      const detEl = $("res-error-details");
      const preEl = $("res-error-pre");
      const repEl = $("res-error-report");
      if (sumEl) {
        if (canRetrySave) {
          sumEl.textContent = tr("res.saveFailSummary");
        } else if ((xsdErrors.length && st.xsd_valid === false) || invalidPath) {
          sumEl.textContent = tr("res.xsdFailSummary");
        } else if (errDetail) {
          sumEl.textContent = errDetail;
        } else {
          sumEl.textContent = tr("res.errLogSummary");
        }
      }
      if (detEl && preEl) {
        const lines = xsdErrors.length ? xsdErrors.slice(0, 8).join("\n") : (errDetail || "");
        detEl.classList.toggle("hidden", !lines);
        preEl.textContent = lines;
      }
      if (repEl) {
        repEl.classList.toggle("hidden", !xsdReport);
        repEl.textContent = xsdReport ? tr("res.xsdReportPrefix", { report: xsdReport }) : "";
      }
    }
    $("res-tiles").classList.add("hidden");
    const metaFail = $("res-meta-line");
    if (metaFail) metaFail.classList.add("hidden");
    return;
  }
  const headEl = $("res-headline");
  headEl.textContent = totalEdits > 0
    ? tr("res.doneFixedHeadline", { places: tp("plural.places", totalEdits) })
    : tr("res.doneCheckedHeadline");
  const breakParts = [];
  if (typoLayout > 0) breakParts.push(tr("res.breakTypo", { count: typoLayout }));
  if (textPunct > 0) breakParts.push(tr("res.breakText", { count: textPunct }));
  if (headingsN > 0) breakParts.push(tr("res.breakHeadings", { count: headingsN }));
  headEl.title = breakParts.join(" · ");

  // used_ai берём из последнего запуска, а после перезагрузки окна — из элемента очереди
  // (сервер отдаёт used_ai: bool|null). Неизвестно (null/undefined) → нейтральный текст.
  const usedAiKnown = res.usedAi ?? (activeQ ? activeQ.used_ai : undefined);
  const resAiOc = itemAiOutcome(activeQ);
  const resAiIncomplete = Boolean(resAiOc && (resAiOc.state === "done_no_ai" || resAiOc.state === "partial"));
  $("res-subline").textContent = pendingReview > 0
    ? tr("res.pendingSub", { count: pendingReview, places: tp("plural.pendingPlaces", pendingReview) })
    : (resAiIncomplete ? aiOutcomeTitle(resAiOc, usedAiKnown) : usedAiKnown === false ? `${TERMS.scenarioTypoOnly}: ${TERMS.scenarioTypoOnlyHint.toLowerCase()}` : tr("res.confidentAppliedSub"));

  if (activeQ && !activeQ.finalized) {
    $("res-subline").textContent += " · " + tr("res.draftNext");
  }

  const revBadge = $("res-review-cnt");
  revBadge.textContent = String(pendingReview);
  revBadge.classList.toggle("hidden", pendingReview === 0);

  const colDefs = [
    [tr("res.colTypo"), typoLayout, false],
    [tr("res.colText"), textPunct, false],
    [tr("res.colHeadings"), headingsN, false],
    [tr("res.colReview"), pendingReview, true],
  ].filter(([, val]) => val > 0);

  if (!colDefs.length && totalEdits > 0) {
    colDefs.push([tr("res.colTotal"), totalEdits, false]);
  }
  const tilesEl = $("res-tiles");
  tilesEl.classList.toggle("hidden", colDefs.length === 0);
  tilesEl.innerHTML = colDefs.map(([lbl, val, isRev]) => {
    if (isRev) {
      return `
        <button class="res-stat-col is-review is-clickable" type="button" data-res-action="review" title="${escapeHtml(tr("res.reviewColTitle"))}">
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
    metaParts.push(tr("res.elapsedMeta", { dur: formatDurationHuman(elapsedSec) }));
  }
  if (
    usedAiFlag
    && resUsage
    && !resUsage.is_local
    && resUsage.cost_usd != null
    && Number(resUsage.cost_usd) > 0
  ) {
    const costText = formatCostUsdShort(resUsage.cost_usd, false);
    if (costText) metaParts.push(tr("res.aiCostMeta", { cost: costText }));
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
      : p.classList.contains("is-partial") ? "is-partial"
      : p.classList.contains("is-skipped") ? "is-skipped" : "";
    const marker = isDone ? SVG_CHECK_XS : '<span class="proc-step-dot" aria-hidden="true"></span>';
    itemsHtml.push(`<span class="proc-step-item ${cls}">${marker}<span>${escapeHtml(lbl)}</span></span>`);
  });
  box.innerHTML = itemsHtml.join("");
}

export function resetStepper(enabledList) {
  const enabled = new Set(enabledList || ["encoding", "structure", "ocr", "headings", "metadata", "proofread", "save"]);
  document.querySelectorAll("#stepper .step-pill").forEach((pill) => {
    const sid = pill.dataset.stage;
    const glyph = pill.querySelector(".step-glyph");
    pill.classList.remove("is-active", "is-done", "is-skipped", "is-partial");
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
  if (state.running) return;
  const activeQ = state.queue.find((x) => x && x.id === state.activeId) || null;
  const pv = state.activePreview && typeof state.activePreview === "object" ? state.activePreview : null;
  const doneSource = (pv && pv.status === "done")
    ? pv
    : (activeQ && activeQ.status === "done" ? activeQ : null);
  if (doneSource) {
    const merged = { ...(activeQ || {}) };
    if (pv) {
      for (const [k, v] of Object.entries(pv)) {
        if (v === undefined || v === null) continue;
        if (k === "stage_states" && (typeof v !== "object" || !Object.keys(v).length)) continue;
        if (k === "completed_stages" && (!Array.isArray(v) || !v.length)) continue;
        merged[k] = v;
      }
    }
    merged.status = "done";
    if (applyDoneBookStepper(merged)) return;
  }
  resetStepper(computeEnabledStagesFromUI());
}

let _stepperBatchDepth = 0;

function beginStepperBatch() {
  _stepperBatchDepth += 1;
}

function endStepperBatch() {
  _stepperBatchDepth = Math.max(0, _stepperBatchDepth - 1);
  if (_stepperBatchDepth === 0) syncProcStepperList();
}

export function setStageState(stageId, st) {
  const pill = document.querySelector(`#stepper .step-pill[data-stage="${stageId}"]`);
  if (!pill) return;
  const glyph = pill.querySelector(".step-glyph");
  pill.classList.remove("is-active", "is-done", "is-skipped", "is-partial");
  if (st === "active") {
    pill.classList.add("is-active");
    if (glyph) glyph.innerHTML = "";
  } else if (st === "done") {
    pill.classList.add("is-done");
    if (glyph) glyph.innerHTML = SVG_CHECK_XS;
  } else if (st === "skipped") {
    pill.classList.add("is-skipped");
    if (glyph) glyph.innerHTML = "";
  } else if (st === "partial") {
    pill.classList.add("is-partial");
    if (glyph) glyph.innerHTML = "";
  } else {
    if (glyph) glyph.innerHTML = "";
  }
  if (_stepperBatchDepth === 0) syncProcStepperList();
}

export { STAGE_ORDER };

export function editStableKey(card) {
  if (!card || typeof card !== "object") return "";
  const rawId = card.id;
  if (rawId !== undefined && rawId !== null && String(rawId).trim() !== "") {
    return String(rawId);
  }
  const pIdx = card.p_idx != null ? String(card.p_idx) : "";
  const spanBefore = card.span_before != null
    ? card.span_before
    : (card.before != null ? card.before : "");
  const spanAfter = card.span_after != null
    ? card.span_after
    : (card.after != null ? card.after : "");
  return `${pIdx}|${String(spanBefore)}=>${String(spanAfter)}`;
}

export function applyDoneBookStepper(payload) {
  if (typeof document === "undefined") return false;
  const states = resolveDoneStageStates(payload);
  if (!states) return false;
  const pills = Array.from(document.querySelectorAll("#stepper .step-pill"));
  if (!pills.length) {
    syncProcStepperList();
    return true;
  }
  for (const pill of pills) {
    const sid = String(pill.dataset.stage || "");
    const st = states[sid];
    pill.classList.remove("is-active", "is-done", "is-skipped", "is-partial");
    const glyph = pill.querySelector(".step-glyph");
    if (st === "done") {
      pill.classList.add("is-done");
      if (glyph) glyph.innerHTML = SVG_CHECK_XS;
    } else if (st === "skipped") {
      pill.classList.add("is-skipped");
      if (glyph) glyph.innerHTML = "";
    } else if (st === "partial") {
      pill.classList.add("is-partial");
      if (glyph) glyph.innerHTML = "";
    } else if (st === "active") {
      pill.classList.add("is-active");
      if (glyph) glyph.innerHTML = "";
    } else if (glyph) {
      glyph.innerHTML = "";
    }
  }
  syncProcStepperList();
  return true;
}

export function applyCompletedStages(completedStages, options = {}) {
  if (typeof document === "undefined") return "";
  const pills = Array.from(document.querySelectorAll("#stepper .step-pill"));
  if (!pills.length) {
    syncProcStepperList();
    return "";
  }
  const rawStageStates = options.stageStates || options.stage_states || null;
  const stageStates = rawStageStates && typeof rawStageStates === "object" ? rawStageStates : {};
  const enabledList = Array.isArray(options.enabledStages) && options.enabledStages.length
    ? options.enabledStages
    : (Array.isArray(options.enabled_stages) && options.enabled_stages.length
      ? options.enabled_stages
      : null);
  const enabledSet = enabledList ? new Set(enabledList.map(String)) : null;

  const byStage = new Map();
  for (const pill of pills) {
    const sid = String(pill.dataset.stage || "");
    if (sid) byStage.set(sid, pill);
  }

  const skipped = new Set();
  if (enabledSet) {
    for (const sid of byStage.keys()) {
      if (!enabledSet.has(sid)) skipped.add(sid);
    }
  } else {
    for (const [sid, pill] of byStage) {
      if (pill.classList.contains("is-skipped")) skipped.add(sid);
    }
  }
  const partial = new Set();
  for (const [sid, st] of Object.entries(stageStates)) {
    if (st === "skipped") skipped.add(String(sid));
    if (st === "partial") partial.add(String(sid));
  }

  const completed = new Set();
  if (Array.isArray(completedStages)) {
    for (const s of completedStages) {
      if (s) completed.add(String(s));
    }
  }
  for (const [sid, st] of Object.entries(stageStates)) {
    if (st === "done") completed.add(String(sid));
  }
  // Продолжение: не сбрасываем уже отмеченные done, если сервер не прислал их снова.
  for (const [sid, pill] of byStage) {
    if (!pill.classList.contains("is-done") || skipped.has(sid)) continue;
    const explicit = stageStates[sid];
    if (explicit === undefined || explicit === "done") completed.add(sid);
  }

  for (const sid of partial) completed.delete(sid);
  const nonSave = STAGE_ORDER.filter((s) => s !== "save");
  const othersDone = nonSave.every((s) => completed.has(s) || skipped.has(s) || partial.has(s));
  const canActivate = (sid) => Boolean(
    sid
    && byStage.has(sid)
    && !partial.has(sid)
    && !skipped.has(sid)
    && !completed.has(sid)
    && (sid !== "save" || othersDone)
  );

  let explicitActive = options.currentStage ? String(options.currentStage) : "";
  if (!explicitActive) {
    for (const sid of STAGE_ORDER) {
      if (stageStates[sid] === "active") {
        explicitActive = sid;
        break;
      }
    }
    if (!explicitActive) {
      for (const [sid, st] of Object.entries(stageStates)) {
        if (st === "active") {
          explicitActive = String(sid);
          break;
        }
      }
    }
  }

  let activeStage = "";
  if (canActivate(explicitActive)) {
    activeStage = explicitActive;
  } else {
    for (const sid of STAGE_ORDER) {
      if (sid === "save" && !othersDone) continue;
      if (skipped.has(sid) || completed.has(sid) || partial.has(sid)) continue;
      if (!byStage.has(sid)) continue;
      activeStage = sid;
      break;
    }
  }

  const instantEls = [$("stepper"), $("proc-stepper-list")].filter(Boolean);
  for (const el of instantEls) el.classList.add("is-resumed-instant");

  for (const pill of pills) {
    const sid = String(pill.dataset.stage || "");
    const isSkipped = skipped.has(sid);
    const isDone = !isSkipped && completed.has(sid);
    const isActive = !isSkipped && !isDone && sid === activeStage;
    pill.classList.toggle("is-skipped", isSkipped);
    pill.classList.toggle("is-partial", !isSkipped && partial.has(sid));
    pill.classList.toggle("is-done", isDone);
    pill.classList.toggle("is-active", isActive);
    const glyph = pill.querySelector(".step-glyph");
    if (glyph) glyph.innerHTML = isDone ? SVG_CHECK_XS : "";
  }
  syncProcStepperList();
  if (instantEls.length) {
    const cleanup = () => {
      for (const el of instantEls) el.classList.remove("is-resumed-instant");
    };
    if (typeof requestAnimationFrame === "function") requestAnimationFrame(cleanup);
    else cleanup();
  }
  return activeStage;
}

export function isResumeItem(item) {
  if (!item || typeof item !== "object") return false;
  if (item.resumed === true) return true;
  if (Array.isArray(item.completed_stages) && item.completed_stages.length > 0) return true;
  if (Number(item.resume_pct || 0) > 0) return true;
  return false;
}

function isResumeItemLoose(item) {
  if (isResumeItem(item)) return true;
  if (!item || typeof item !== "object") return false;
  return Boolean(item.has_checkpoint && Number(item.checkpoint_pct || 0) > 0);
}

const BOOK_PCT_KEYS = ["item_pct", "checkpoint_pct", "overall_pct", "resume_pct", "resumePct", "progress_pct"];

function normalizeBookPct(value) {
  if (value === null || value === undefined || value === "") return null;
  const num = Number(value);
  if (!Number.isFinite(num)) return null;
  return Math.max(0, Math.min(100, Math.round(num)));
}

function hasBookPctField(source) {
  const s = source && typeof source === "object" ? source : {};
  return BOOK_PCT_KEYS.some((key) => normalizeBookPct(s[key]) != null);
}

function resolveBookPct(source, fallback = null) {
  const s = source && typeof source === "object" ? source : {};
  let best = null;
  for (const key of BOOK_PCT_KEYS) {
    const pct = normalizeBookPct(s[key]);
    if (pct == null) continue;
    if (best == null || pct > best) best = pct;
  }
  if (best != null) return best;
  const fb = normalizeBookPct(fallback);
  return fb != null ? fb : 0;
}

function resolveActiveRunItem(ev) {
  const evId = ev && ev.item_id != null ? String(ev.item_id) : "";
  if (evId) {
    const byEvent = state.queue.find((x) => x && x.id === evId);
    if (byEvent) return byEvent;
  }
  const runId = state.runItemId || state.activeId;
  if (runId) {
    const byRun = state.queue.find((x) => x && x.id === runId);
    if (byRun) return byRun;
  }
  return state.queue.find((x) => x && x.status === "stopped") || state.queue[0] || null;
}

function recomputeEditCountersFromPreview(t) {
  const edits = (state.activePreview && Array.isArray(state.activePreview.edits))
    ? state.activePreview.edits
    : [];
  const groups = Object.create(null);
  let accepted = 0;
  let review = 0;
  for (const card of edits) {
    if (!card || typeof card !== "object") continue;
    if (card.decision === "pending") review += 1;
    else if (card.decision !== "rejected") accepted += 1;
    const lbl = card.group_label || KIND_LABELS[card.kind] || tr("rev.kindEdit");
    groups[lbl] = (groups[lbl] || 0) + 1;
  }
  t.acceptedCount = accepted;
  t.reviewCount = review;
  t.liveGroupCounts = groups;
  if (edits.length && !t.lastEdit) t.lastEdit = edits[edits.length - 1];
}

function mergeEditsIntoActivePreview(itemId, incomingEdits, options = {}) {
  if (!Array.isArray(incomingEdits)) return { changed: false, editsCount: 0 };
  const targetId = itemId || (state.activePreview && state.activePreview.id) || state.activeId;
  if (!targetId) return { changed: false, editsCount: 0 };
  if (incomingEdits.length === 0 && (!state.activePreview || state.activePreview.id !== targetId)) {
    return { changed: false, editsCount: 0 };
  }
  let freshPreview = false;
  if (!state.activePreview || state.activePreview.id !== targetId) {
    state.activePreview = { ok: true, id: targetId, edits: [], metadata: {} };
    freshPreview = true;
  } else if (!Array.isArray(state.activePreview.edits)) {
    state.activePreview.edits = [];
    resetPreviewEditCaches(state.activePreview);
    freshPreview = true;
  }
  const preview = state.activePreview;
  const edits = preview.edits;
  const keyToIdx = ensureEditKeyIndex(preview);
  const keySet = ensureEditKeySet(preview);
  const t = state.procTelemetry || (state.procTelemetry = createEmptyProcTelemetry());
  if (!t.liveGroupCounts) t.liveGroupCounts = Object.create(null);
  const fullRecompute = options.fullRecompute === true || freshPreview;
  let changed = false;
  for (const raw of incomingEdits) {
    if (!raw || typeof raw !== "object") continue;
    const key = editStableKey(raw);
    if (!key) continue;
    if (keyToIdx.has(key)) {
      const existing = edits[keyToIdx.get(key)];
      if (existing && typeof existing === "object") {
        const oldLabel = existing.group_label || KIND_LABELS[existing.kind] || tr("rev.kindEdit");
        let updated = false;
        for (const [k, v] of Object.entries(raw)) {
          if (k === "decision" || k === "id") continue;
          if (v === undefined || v === null) continue;
          if (existing[k] === undefined || existing[k] === null || existing[k] === "") {
            existing[k] = v;
            updated = true;
          }
        }
        if (updated) {
          changed = true;
          if (!fullRecompute) {
            const newLabel = existing.group_label || KIND_LABELS[existing.kind] || tr("rev.kindEdit");
            if (newLabel !== oldLabel) {
              const prevCnt = Number(t.liveGroupCounts[oldLabel] || 0);
              if (prevCnt <= 1) delete t.liveGroupCounts[oldLabel];
              else t.liveGroupCounts[oldLabel] = prevCnt - 1;
              t.liveGroupCounts[newLabel] = Number(t.liveGroupCounts[newLabel] || 0) + 1;
            }
          }
        }
      }
    } else {
      edits.push(raw);
      keyToIdx.set(key, edits.length - 1);
      keySet.add(key);
      changed = true;
      if (!fullRecompute) {
        if (raw.decision === "pending") t.reviewCount = Number(t.reviewCount || 0) + 1;
        else if (raw.decision !== "rejected") t.acceptedCount = Number(t.acceptedCount || 0) + 1;
        const lbl = raw.group_label || KIND_LABELS[raw.kind] || tr("rev.kindEdit");
        t.liveGroupCounts[lbl] = Number(t.liveGroupCounts[lbl] || 0) + 1;
      }
    }
  }
  if (fullRecompute) {
    recomputeEditCountersFromPreview(t);
  } else if (edits.length && !t.lastEdit) {
    t.lastEdit = edits[edits.length - 1];
  }
  preview._editCountsCache = null;
  preview._editGroupCache = null;
  if ($("proc-live-badge")) $("proc-live-badge").textContent = String(edits.length);
  if (state.procView === "live") {
    if (typeof requestAnimationFrame === "function") scheduleLivePreviewRender();
    else renderProcLivePreview();
  }
  if ((changed || incomingEdits.length > 0) && !state.running && typeof document !== "undefined") {
    renderEditsFeed();
  }
  return { changed, editsCount: edits.length };
}

export function restoreResumePayload(payload, options = {}) {
  const p = payload && typeof payload === "object" ? payload : {};
  const t = state.procTelemetry || (state.procTelemetry = createEmptyProcTelemetry());
  if (!t.liveGroupCounts) t.liveGroupCounts = Object.create(null);
  const itemId = options.itemId || p.item_id || p.id || state.activeId || null;

  const completedStages = Array.isArray(p.completed_stages)
    ? p.completed_stages
    : (Array.isArray(p.completedStages) ? p.completedStages : []);
  const stageStates = p.stage_states && typeof p.stage_states === "object"
    ? p.stage_states
    : (p.stageStates && typeof p.stageStates === "object" ? p.stageStates : null);
  const hasStageInfo = completedStages.length > 0
    || Boolean(stageStates && Object.keys(stageStates).length > 0)
    || p.resumed === true
    || p.resume_pct != null
    || p.resumePct != null
    || options.forceStages === true
    || (Array.isArray(options.enabledStages) && options.enabledStages.length > 0);

  let activeStage = "";
  if (options.skipStages) {
    if (typeof document !== "undefined") {
      const ap = document.querySelector("#stepper .step-pill.is-active");
      activeStage = ap && ap.dataset ? String(ap.dataset.stage || "") : "";
    }
  } else if (hasStageInfo) {
    activeStage = applyCompletedStages(completedStages, {
      stageStates: stageStates || undefined,
      currentStage: options.currentStage || p.current_stage || "",
      enabledStages: options.enabledStages || options.enabled_stages || p.enabled_stages || p.enabledStages || undefined,
    });
  }

  // Согласованный процент книги: item_pct/checkpoint_pct/overall_pct из payload
  // важнее общего/очередного pct и не подменяется долей порций.
  let targetPct = 0;
  if (hasBookPctField(p)) {
    targetPct = resolveBookPct(p, 0);
  } else {
    const pctNum = p.pct != null ? Number(p.pct) : NaN;
    const pctExactNum = p.pct_exact != null ? Number(p.pct_exact) : pctNum;
    if (Number.isFinite(pctExactNum)) targetPct = Math.max(targetPct, pctExactNum);
    if (Number.isFinite(pctNum)) targetPct = Math.max(targetPct, pctNum);
    targetPct = Math.max(0, Math.min(100, Math.round(targetPct)));
  }
  if (targetPct > 0) {
    t.basePctExact = Math.max(Number(t.basePctExact || 0), targetPct);
    t.displayPctExact = Math.max(Number(t.displayPctExact || 0), targetPct);
  }
  state.lastPct = Math.max(Number(state.lastPct || 0), Math.round(Number(t.displayPctExact || 0)));

  if (p.total_batches != null) {
    const tb = Number(p.total_batches);
    if (Number.isFinite(tb)) t.batchTotal = tb;
  }
  const curRaw = p.current_batch != null
    ? p.current_batch
    : (p.batch_index != null ? p.batch_index : p.completed_batches);
  if (curRaw != null) {
    const cb = Number(curRaw);
    if (Number.isFinite(cb)) t.batchIdx = cb;
  }
  if (p.chunk_index != null) {
    const ci = Number(p.chunk_index);
    if (Number.isFinite(ci)) t.chunkIndex = ci;
  }

  if (p.usage && typeof p.usage === "object" && Object.keys(p.usage).length > 0) {
    const u = p.usage;
    const prev = t.usage && typeof t.usage === "object" ? t.usage : {};
    t.usage = {
      prompt_tokens: Number(u.prompt_tokens != null ? u.prompt_tokens : (prev.prompt_tokens || 0)),
      completion_tokens: Number(u.completion_tokens != null ? u.completion_tokens : (prev.completion_tokens || 0)),
      cached_tokens: Number(u.cached_tokens != null ? u.cached_tokens : (prev.cached_tokens || 0)),
      reasoning_tokens: Number(u.reasoning_tokens != null ? u.reasoning_tokens : (prev.reasoning_tokens || 0)),
      total_tokens: Number(u.total_tokens != null ? u.total_tokens : (prev.total_tokens || 0)),
      cost_usd: u.cost_usd != null
        ? u.cost_usd
        : (p.cost_usd != null ? p.cost_usd : prev.cost_usd),
      is_local: u.is_local != null ? Boolean(u.is_local) : Boolean(prev.is_local),
      estimated: u.estimated != null ? Boolean(u.estimated) : Boolean(prev.estimated),
      input_per_1m: u.input_per_1m != null ? u.input_per_1m : prev.input_per_1m,
      output_per_1m: u.output_per_1m != null ? u.output_per_1m : prev.output_per_1m,
    };
  } else if (p.cost_usd != null) {
    const prev = t.usage && typeof t.usage === "object" ? t.usage : {};
    t.usage = { ...prev, cost_usd: p.cost_usd };
  }
  if (Array.isArray(p.auto_dictionary) && p.auto_dictionary.length > 0) {
    t.autoDictionary = p.auto_dictionary.slice();
  }

  let editsChanged = false;
  if (!options.skipEdits && Array.isArray(p.edits)) {
    const merged = mergeEditsIntoActivePreview(itemId, p.edits, { fullRecompute: true });
    editsChanged = Boolean(merged && merged.changed);
  } else if (!options.skipEdits && itemId && state.activePreview && state.activePreview.id === itemId) {
    const count = Array.isArray(state.activePreview.edits) ? state.activePreview.edits.length : 0;
    if ($("proc-live-badge")) $("proc-live-badge").textContent = String(count);
  }

  if (activeStage) {
    t.stageId = activeStage;
  } else if (p.stage_id === "proofread" || (stageStates && stageStates.proofread === "active")) {
    t.stageId = "proofread";
  }
  if (t.stageId === "proofread" && Number(t.batchTotal || 0) > 0) {
    const remBatches = Math.max(1, t.batchTotal - Number(t.batchIdx || 0) + 1);
    const batchSpan = Math.min(18, Math.max(0.4, (98 - t.basePctExact) / remBatches));
    t.nextBatchPctExact = Math.min(
      98.5,
      Math.max(Number(t.nextBatchPctExact || 0), t.basePctExact + batchSpan)
    );
  }

  const barW = `${Math.min(100, Number(t.displayPctExact || 0)).toFixed(1)}%`;
  if ($("proc-progress-bar")) $("proc-progress-bar").style.width = barW;
  if ($("tel-progress-bar")) $("tel-progress-bar").style.width = barW;
  const pctStr = formatPctDisplay(t.displayPctExact, state.lastPct || 0);
  if ($("tel-pct")) $("tel-pct").textContent = pctStr;
  const resumedItem = state.queue.find((x) => x && x.id === (options.itemId || state.runItemId || state.activeId));
  if (resumedItem) resumedItem.item_pct = Math.max(Number(resumedItem.item_pct || 0), Math.round(Math.min(100, Number(t.displayPctExact || 0))));
  applyRunButtonPct();

  const phraseEl = $("proc-human-phrase");
  if (phraseEl) {
    let phrase = options.resetPhrase ? "" : (phraseEl.dataset.phrase || "");
    if (!phrase) {
      const sid = activeStage || t.stageId || "";
      phrase = sid ? humanStagePhrase(sid) : tr("proc.prepStep");
      phraseEl.dataset.phrase = phrase;
    }
    phraseEl.textContent = `${phrase} · ${pctStr}`;
  }

  if (typeof document !== "undefined") {
    if (typeof requestAnimationFrame === "function") scheduleProcTelemetryRender();
    else renderProcTelemetry();
  }

  return {
    resumed: Boolean(p.resumed || options.resumed || hasStageInfo),
    editsChanged,
    activeStage,
    itemId,
  };
}

export function syncResumePreviewDisplay(preview, itemId) {
  if (!preview || typeof preview !== "object") return false;
  if (preview.status === "done") {
    applyDoneBookStepper(preview);
    return true;
  }
  const hasResume = preview.resumed === true
    || (Array.isArray(preview.completed_stages) && preview.completed_stages.length > 0)
    || Number(preview.resume_pct || 0) > 0;
  if (!hasResume) return false;
  const id = itemId || preview.id || state.activeId || null;
  restoreResumePayload(
    { ...preview, item_id: id },
    { itemId: id, skipEdits: true, resetPhrase: true }
  );
  return true;
}

export function syncPreviewStepper(pv, itemId) {
  if (!pv || typeof pv !== "object") return false;
  if (pv.status === "done") {
    return applyDoneBookStepper(pv);
  }
  const hasResume = pv.resumed === true
    || (Array.isArray(pv.completed_stages) && pv.completed_stages.length > 0)
    || Number(pv.resume_pct || 0) > 0;
  if (!hasResume) return false;
  return syncResumePreviewDisplay(pv, itemId);
}

export function updateCounters(t) {
  state.lastTotals = t || {};
}

export function syncRunControls() {
  const hasQueue = state.queue.length > 0;
  const runBtn = $("btn-run");
  if (runBtn) {
    const toEnqueueCount = state.running
      ? state.queue.filter((x) => x && state.checkedQueueIds && state.checkedQueueIds.has(x.id) && x.status !== "running" && !x.in_current_run).length
      : 0;
    runBtn.disabled = state.running ? (toEnqueueCount === 0) : !hasQueue;
    runBtn.setAttribute("aria-disabled", String(runBtn.disabled));
    if (state.running && $("btn-run-label")) {
      $("btn-run-label").textContent = toEnqueueCount > 0
        ? tr("sidebar.runAddQueue", { count: toEnqueueCount })
        : (currentRunPct() > 0 ? tr("proc.runPctBtn", { pct: currentRunPct() }) : tr("sidebar.runningLabel"));
    }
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
  if (isRunning && !state.running) {
    state.runPct = 0;
    state.runPctServer = null;
    state.itemStageById = Object.create(null);
  }
  if (!isRunning) {
    state.rateLimitIds.clear();
    state.runPctServer = null;
  }
  state.running = isRunning;
  if (isRunning && $("run-cost-box")) $("run-cost-box").classList.add("hidden");
  if (!isRunning) refreshCostEstimate();
  syncRunControls();
  $("btn-run").classList.toggle("is-busy", isRunning);
  $("btn-stop").disabled = !isRunning;
  if ($("proc-top-eta")) $("proc-top-eta").classList.toggle("hidden", !isRunning);
  if ($("live-batch-strip")) {
    const activeQ = state.queue.find((x) => x.id === state.activeId);
    const viewingProc = Boolean(isRunning && activeQ && activeQ.status === "running");
    $("live-batch-strip").classList.toggle("hidden", !viewingProc);
  }
  $("btn-run-icon").innerHTML = isRunning ? SVG_SPINNER : SVG_PLAY;
  if (isRunning) {
    $("btn-run-label").textContent = tr("sidebar.runningLabel");
    startRunClock();
  } else {
    stopRunClock();
    state.runStartedAtMs = 0;
    state.etaAnchorSec = null;
    state.etaAnchorMs = 0;
    state.etaText = tr("proc.etaCalc");
    $("btn-run-fill").style.width = "0%";
    updateRunButtonLabel();
  }
  renderHeaderAiStatus();
  updateBookEditableState();
  updateWorkspaceVisibility();
  if (!isRunning) syncActiveBookHeader();
  setPollRate(desiredPollRate());
}

// Поллинг событий от Python-движка

function desiredPollRate() {
  const info = updateUi.info || {};
  const phase = String(info.phase || "");
  const updateActive = updateBusy(info)
    || phase === "downloading"
    || phase === "preparing"
    || phase === "cancelling"
    || phase === "stopping"
    || phase === "installing";
  if (updateActive) return 300;
  return state.running ? 150 : 750;
}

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
    if (ev.type === "import_start") {
      startImportBatch(ev.batch_id, ev);
      continue;
    }
    if (ev.type === "import_progress") {
      updateImportBatch(ev.batch_id, ev);
      continue;
    }
    if (ev.type === "import_batch") {
      const items = Array.isArray(ev.items) ? ev.items : [];
      if (items.length) {
        if (!Array.isArray(state.queue)) state.queue = [];
        const haveIds = new Set(state.queue.map((x) => x && x.id));
        const fresh = [];
        for (const it of items) {
          if (it && it.id && !haveIds.has(it.id)) {
            haveIds.add(it.id);
            state.queue.push(it);
            fresh.push(it);
          }
        }
        if (!state.running && ev.active_id && !state.activeId) {
          state.activeId = ev.active_id;
          state.libraryOpen = false;
        }
        if (fresh.length) appendQueueItems(fresh);
      }
      updateImportBatch(ev.batch_id, ev);
      continue;
    }
    if (ev.type === "queue_item_meta") {
      if (Array.isArray(state.queue) && ev.item_id) {
        const it = state.queue.find((x) => x && x.id === ev.item_id);
        if (it) {
          if (ev.cover_url) it.cover_url = ev.cover_url;
          if (ev.book_title) it.book_title = ev.book_title;
          if (ev.book_author !== undefined) it.book_author = ev.book_author;
          if (ev.book_author_display !== undefined) it.book_author_display = ev.book_author_display;
          patchQueueItemMeta(ev);
        }
      }
      continue;
    }
    if (ev.type === "queue_meta_audit") {
      handleQueueAuditEvent(ev);
      continue;
    }
    if (ev.type === "import_done") {
      if (!finishImportBatch(ev.batch_id, ev)) continue;
      const summary = showImportReport(ev) || { added: 0, skipped: 0, rejected: 0, errors: 0, warnings: 0, issues: [] };
      const issues = Array.isArray(summary.issues) ? summary.issues : [];
      if (ev.ok === false) {
        showToast(ev.message || tr("proc.importAddFail"), "warn");
      } else if (issues.length) {
        showToast(TERMS.importSummary(0, issues.length), "warn", { label: tr("proc.importDetails"), onClick: () => renderImportReport(ev) });
      }
      continue;
    }
    if (ev.type === "queue_dropped") {
      if (ev.batch_id && !finishImportBatch(ev.batch_id, ev)) {
        if (Array.isArray(ev.queue) && ev.queue.length) {
          state.queue = ev.queue;
          needQueueRender = true;
        }
        continue;
      }
      const summary = showImportReport(ev) || { added: 0, skipped: 0, rejected: 0, errors: 0, warnings: 0, issues: [] };
      const added = Number(ev.added != null ? ev.added : summary.added) || 0;
      const issues = Array.isArray(summary.issues) ? summary.issues : [];
      if (ev.ok === false) {
        showToast(ev.message || tr("proc.importAddFail"), "warn");
        continue;
      }
      if (Array.isArray(ev.queue) && ev.queue.length) {
        state.queue = ev.queue;
      } else if (!Array.isArray(state.queue)) {
        state.queue = [];
      }
      needQueueRender = true;
      if (!state.running) {
        state.libraryOpen = false;
        state.lastRunResult = null;
        state.workspaceForceReview = false;
        state.activeId = ev.active_id || state.activeId;
        if (ev.preview && ev.preview.ok) {
          applyPreviewPayload(ev.preview);
          syncResumePreviewDisplay(ev.preview, ev.active_id || ev.preview.id);
        } else clearPreview(false);
      }
      if (added > 0) {
        if (issues.length) {
          const skippedTotal = (Number(summary.skipped) || 0) + (Number(summary.rejected) || 0);
          const missed = skippedTotal > 0 ? skippedTotal : issues.length;
          showToast(TERMS.importSummary(added, missed), "warn", { label: tr("proc.importDetails"), onClick: () => renderImportReport(ev) });
        } else {
          showToast(TERMS.importSummary(added, 0), "ok");
        }
      } else if (issues.length) {
        showToast(TERMS.importSummary(0, issues.length), "warn", { label: tr("proc.importDetails"), onClick: () => renderImportReport(ev) });
      } else {
        showToast(tr("proc.importNoSupported"), "info");
      }
    } else if (ev.type === "run_start") {
      cancelScheduledRenders();
      const runQueue = Array.isArray(ev.queue) ? ev.queue : state.queue;
      const prevQueue = Array.isArray(state.queue) ? state.queue : [];
      const resumeIds = runQueue.filter((x) => x && isResumeItemLoose(x)).map((x) => x.id);
      const resumeRun = resumeIds.length > 0
        || (!Array.isArray(ev.queue) && prevQueue.some((x) => x && isResumeItemLoose(x)));
      state._runResumed = resumeRun;
      state._runResumedIds = resumeIds.length
        ? resumeIds
        : prevQueue.filter((x) => x && isResumeItemLoose(x)).map((x) => x.id);
      state.libraryOpen = false;
      hideAlert();
      state.workspaceForceReview = false;
      state.lastRunResult = null;
      state.runItemId = state.activeId || state.runItemId || null;
      state.activeRunIds = [];
      state.procTelemetryById = Object.create(null);
      state.runPreviewsById = Object.create(null);
      state.runPreview = state.activePreview || state.runPreview || null;
      state.runStartedAtMs = Date.now();
      state.etaAnchorSec = null;
      state.etaAnchorMs = 0;
      state.etaText = tr("proc.etaCalc");
      state.xmlDirty = false;
      state.logDirty = false;
      if (typeof _xmlWrapMirror !== "undefined" && _xmlWrapMirror) _xmlWrapMirror.innerHTML = "";
      $("xml-editor").value = "";
      $("xml-highlight").innerHTML = "";
      $("xml-right-book").innerHTML = "";
      $("xml-right-diff").innerHTML = "";
      if (resumeRun) {
        const t = state.procTelemetry || (state.procTelemetry = createEmptyProcTelemetry());
        if (!t.liveGroupCounts) t.liveGroupCounts = Object.create(null);
        t.phase = "idle";
        t.phaseDetail = ev.use_ai ? tr("proc.connectLocalAi") : TERMS.scenarioTypoOnly;
        t.tokens = 0;
        t.tokPerSec = 0;
        t.reqElapsedSec = 0;
        t.phaseStartedAtMs = Date.now();
        // Процент от прошлого прогона (100%) не должен «залипать» при продолжении
        state.lastPct = 0;
        t.basePctExact = 0;
        t.displayPctExact = 0;
        t.nextBatchPctExact = 0;
        setRunningUI(true);
        state.queue = ev.queue || state.queue;
        needQueueRender = true;
        $("telemetry-strip").classList.remove("hidden");
        $("tel-progress-wrap").classList.remove("hidden");
        $("tel-dot").className = "tel-dot is-running";
        $("tel-title").textContent = tr("proc.resuming");
        $("proc-top-timer").textContent = "00:00";
        $("proc-top-eta").textContent = tr("proc.etaWithVal", { val: tr("proc.etaCalc") });
        $("proc-sub-detail").textContent = t.phaseDetail;
        const resumeItem = state.queue.find((x) => x && x.id === state.activeId && isResumeItemLoose(x))
          || state.queue.find((x) => x && isResumeItemLoose(x))
          || state.queue.find((x) => x && x.id === state.activeId)
          || state.queue[0]
          || null;
        const phraseEl = $("proc-human-phrase");
        if (phraseEl) phraseEl.dataset.phrase = "";
        const rp = resumeItem
          ? (resumeItem.resume_pct != null
            ? resumeItem.resume_pct
            : (resumeItem.checkpoint_pct != null ? resumeItem.checkpoint_pct : 0))
          : 0;
        const tb = resumeItem && Number(resumeItem.checkpoint_total || 0) > 0
          ? resumeItem.checkpoint_total
          : undefined;
        const cb = resumeItem && resumeItem.current_batch != null
          ? resumeItem.current_batch
          : undefined;
        const cbDone = resumeItem && resumeItem.checkpoint_completed != null
          ? resumeItem.checkpoint_completed
          : undefined;
        restoreResumePayload({
          item_id: resumeItem ? resumeItem.id : state.activeId,
          resumed: true,
          completed_stages: resumeItem && Array.isArray(resumeItem.completed_stages)
            ? resumeItem.completed_stages
            : [],
          resume_pct: rp,
          current_batch: cb,
          total_batches: tb,
          completed_batches: cbDone,
          usage: resumeItem && resumeItem.ai_usage ? resumeItem.ai_usage : undefined,
        }, {
          itemId: resumeItem ? resumeItem.id : state.activeId,
          enabledStages: ev.enabled_stages,
          resetPhrase: true,
          skipEdits: true,
        });
        renderProcTelemetry();
      } else {
        state.lastPct = 0;
        resetProcTelemetry(false);
        state.procTelemetry.phaseDetail = ev.use_ai ? tr("proc.connectLocalAi") : TERMS.scenarioTypoOnly;
        setRunningUI(true);
        state.queue = ev.queue || state.queue;
        needQueueRender = true;
        $("telemetry-strip").classList.remove("hidden");
        $("tel-progress-wrap").classList.remove("hidden");
        $("tel-dot").className = "tel-dot is-running";
        $("tel-title").textContent = tr("proc.preparing");
        $("tel-pct").textContent = "0%";
        $("tel-progress-bar").style.width = "0%";
        $("proc-top-timer").textContent = "00:00";
        $("proc-top-eta").textContent = tr("proc.etaWithVal", { val: tr("proc.etaCalc") });
        $("proc-progress-bar").style.width = "0%";
        $("proc-human-phrase").textContent = tr("proc.prepPct", { pct: 0 });
        $("proc-sub-detail").textContent = ev.use_ai ? tr("proc.connectLocalAi") : TERMS.scenarioTypoOnly;
        renderProcTelemetry();
        updateCounters({});
        resetStepper(ev.enabled_stages);
      }
      state.editsVisibleLimit = 50;
      state.collapsedChapters.clear();
      state.logLines = [];
      state.logEntries = [];
      renderLogs();
    } else if (ev.type === "file_start") {
      cancelScheduledRenders();
      const it = ev.item;
      const idx = state.queue.findIndex((x) => x.id === it.id);
      if (idx >= 0) state.queue[idx] = { ...state.queue[idx], ...it };
      const previousRunId = state.runItemId;
      const activeItemObj = state.queue.find((x) => x.id === state.activeId);
      const isActiveStillProcessing = Boolean(activeItemObj && activeItemObj.status === "running" && state.activeId !== it.id);
      const viewRun = !state.libraryOpen && !isActiveStillProcessing && (
        !state.activeId || state.activeId === it.id || state.activeId === previousRunId
      );
      if (viewRun || !state.runItemId) state.runItemId = it.id;
      if (viewRun) state.activeId = it.id;
      if (!state.runPreviewsById) state.runPreviewsById = Object.create(null);
      if (!state.procTelemetryById) state.procTelemetryById = Object.create(null);
      let previewObj = state.runPreviewsById[it.id] || (viewRun ? state.activePreview : null);
      if (!previewObj || previewObj.id !== it.id) {
        previewObj = { ok: true, id: it.id, edits: [], metadata: {} };
        if (viewRun) {
          state.editsVisibleLimit = 50;
          state.collapsedChapters.clear();
          if ($("edits-feed")) $("edits-feed").innerHTML = "";
        }
      }
      if (!Array.isArray(previewObj.edits)) {
        previewObj.edits = [];
        resetPreviewEditCaches(previewObj);
      }
      state.runPreviewsById[it.id] = previewObj;
      if (viewRun) {
        state.runPreview = previewObj;
        state.activePreview = previewObj;
      }
      if (!viewRun) {
        const bgTel = createEmptyProcTelemetry();
        if (it.ai_usage) bgTel.usage = it.ai_usage;
        state.procTelemetryById[it.id] = bgTel;
        needQueueRender = true;
        continue;
      }
      needQueueRender = true;
      const resumeIds = Array.isArray(state._runResumedIds) ? state._runResumedIds : [];
      const wasResumedRun = Boolean(state._runResumed)
        && (resumeIds.length === 0 || resumeIds.includes(it.id));
      const resume = isResumeItem(it) || wasResumedRun;
      $("tel-title").textContent = tr("proc.telWorking", { title: it.book_title || it.name });
      $("proc-cover").innerHTML = renderCoverTileHtml(it);
      $("proc-book-title").textContent = it.book_title || it.name;
      $("proc-book-author").textContent = normalizeAuthorDisplay(it.book_author_display || it.author_display || normalizeAuthorDisplay(it.book_author));
      if (resume) {
        const t = state.procTelemetry || (state.procTelemetry = createEmptyProcTelemetry());
        if (!t.liveGroupCounts) t.liveGroupCounts = Object.create(null);
        t.phase = "idle";
        t.phaseDetail = "";
        t.tokens = 0;
        t.tokPerSec = 0;
        t.reqElapsedSec = 0;
        t.phaseStartedAtMs = Date.now();
        t.stageId = "";
        t.stageLabel = "";
        // Новая книга: процент считается заново, а не от предыдущей
        state.lastPct = 0;
        t.basePctExact = 0;
        t.displayPctExact = 0;
        t.nextBatchPctExact = 0;
        const phraseEl = $("proc-human-phrase");
        if (phraseEl) phraseEl.dataset.phrase = "";
        const rp = it.resume_pct != null
          ? it.resume_pct
          : (it.checkpoint_pct != null ? it.checkpoint_pct : 0);
        const tb = it.total_batches != null
          ? it.total_batches
          : (Number(it.checkpoint_total || 0) > 0 ? it.checkpoint_total : undefined);
        const cb = it.current_batch != null
          ? it.current_batch
          : (it.completed_batches != null ? it.completed_batches : undefined);
        const cbDone = it.completed_batches != null ? it.completed_batches : undefined;
        restoreResumePayload({
          item_id: it.id,
          resumed: true,
          completed_stages: Array.isArray(it.completed_stages) ? it.completed_stages : [],
          resume_pct: rp,
          current_batch: cb,
          total_batches: tb,
          completed_batches: cbDone,
          chunk_index: it.chunk_index,
          usage: it.ai_usage || undefined,
        }, {
          itemId: it.id,
          enabledStages: ev.enabled_stages,
          resetPhrase: true,
          forceStages: true,
          skipEdits: true,
        });
        if (viewRun && $("proc-live-badge")) {
          $("proc-live-badge").textContent = String(previewObj.edits.length);
        }
        renderProcTelemetry();
      } else {
        state.lastPct = 0;
        resetProcTelemetry(Number(ev.index || 0) > 0);
        resetStepper(ev.enabled_stages);
        $("proc-human-phrase").textContent = tr("proc.prepPct", { pct: 0 });
        renderProcTelemetry();
        previewObj.edits = [];
        resetPreviewEditCaches(previewObj);
        state.runPreview = previewObj;
        if (viewRun) {
          state.activePreview = previewObj;
          if ($("edits-feed")) $("edits-feed").innerHTML = "";
        }
        if ($("proc-live-badge")) $("proc-live-badge").textContent = "0";
      }
    } else if (ev.type === "stage") {
      if (ev.item_id && state.runItemId && ev.item_id !== state.runItemId) {
        if (ev.state === "active") {
          if (!state.procTelemetryById) state.procTelemetryById = Object.create(null);
          const bg = state.procTelemetryById[ev.item_id] || (state.procTelemetryById[ev.item_id] = createEmptyProcTelemetry());
          bg.stageId = ev.stage_id || "";
          bg.phaseDetail = humanStagePhrase(ev.stage_id);
          state.itemStageById[ev.item_id] = bg.phaseDetail;
        }
        continue;
      }
      setStageState(ev.stage_id, ev.state);
      if (ev.state === "active") {
        const t = state.procTelemetry || (state.procTelemetry = createEmptyProcTelemetry());
        t.stageId = ev.stage_id || "";
        if (ev.stage_id !== "proofread") {
          t.batchIdx = 0;
          t.batchTotal = 0;
          t.parasDone = 0;
          t.parasInBatch = 0;
          t.parasTotal = 0;
          t.itemsDone = 0;
          t.itemsInBatch = 0;
          t.itemsTotal = 0;
          t.itemUnit = "";
          t.scopeLabel = "";
          t.chapter = "";
          t.phase = "idle";
          t.phaseDetail = humanStagePhrase(ev.stage_id);
        }
        const phrase = humanStagePhrase(ev.stage_id);
        const stageItemId = ev.item_id || state.runItemId;
        if (stageItemId) state.itemStageById[stageItemId] = phrase;
        $("proc-human-phrase").textContent = `${phrase} · ${formatPctDisplay(t.displayPctExact, state.lastPct || 0)}`;
        $("proc-human-phrase").dataset.phrase = phrase;
        const cur = state.queue.find((x) => x.id === ev.item_id);
        if (!ev.item_id || state.activeId === ev.item_id) {
          $("tel-title").textContent = `${cur ? (cur.book_title || cur.name) + " · " : ""}${phrase}`;
        }
        scheduleProcTelemetryRender();
      }
    } else if (ev.type === "batch") {
      const cur = state.queue.find((x) => x.id === ev.item_id);
      if (cur) {
        cur.stage_detail = tr("proc.stageBatchDetail", { label: ev.stage_label, idx: ev.batch_idx, total: ev.batch_total });
      }
      if (ev.item_id && state.runItemId && ev.item_id !== state.runItemId) {
        if (!state.procTelemetryById) state.procTelemetryById = Object.create(null);
        const bg = state.procTelemetryById[ev.item_id] || (state.procTelemetryById[ev.item_id] = createEmptyProcTelemetry());
        bg.stageId = ev.stage_id || bg.stageId;
        bg.stageLabel = ev.stage_label || "";
        bg.batchIdx = Number(ev.batch_idx || 0);
        bg.batchTotal = Number(ev.batch_total || 0);
        bg.phase = "prefill";
        bg.phaseDetail = ev.detail || tr("proc.phaseSending");
        bg.phaseStartedAtMs = Date.now();
        continue;
      }
      const t = state.procTelemetry || (state.procTelemetry = createEmptyProcTelemetry());
      t.stageId = ev.stage_id || t.stageId;
      t.stageLabel = ev.stage_label || "";
      t.batchIdx = Number(ev.batch_idx || 0);
      t.batchTotal = Number(ev.batch_total || 0);
      const itemsDoneVal = ev.items_done != null ? ev.items_done : ev.paragraphs_done;
      const itemsInBatchVal = ev.items_in_batch != null ? ev.items_in_batch : ev.paragraphs_in_batch;
      const itemsTotalVal = ev.items_total != null ? ev.items_total : ev.paragraphs_total;
      if (itemsDoneVal != null) t.itemsDone = Number(itemsDoneVal);
      if (itemsInBatchVal != null) t.itemsInBatch = Number(itemsInBatchVal);
      if (itemsTotalVal != null) t.itemsTotal = Number(itemsTotalVal);
      if (ev.item_unit) t.itemUnit = String(ev.item_unit);
      const scopeVal = ev.scope_label != null ? ev.scope_label : ev.chapter;
      if (scopeVal) t.scopeLabel = String(scopeVal);
      if (ev.paragraphs_done != null) t.parasDone = Number(ev.paragraphs_done);
      else if (itemsDoneVal != null && t.stageId === "proofread") t.parasDone = Number(itemsDoneVal);
      if (ev.paragraphs_in_batch != null) t.parasInBatch = Number(ev.paragraphs_in_batch);
      else if (itemsInBatchVal != null && t.stageId === "proofread") t.parasInBatch = Number(itemsInBatchVal);
      if (ev.paragraphs_total != null) t.parasTotal = Number(ev.paragraphs_total);
      else if (itemsTotalVal != null && t.stageId === "proofread") t.parasTotal = Number(itemsTotalVal);
      if (ev.chapter) t.chapter = String(ev.chapter);
      else if (scopeVal) t.chapter = String(scopeVal);
      t.tokens = 0;
      t.tokPerSec = 0;
      t.reqElapsedSec = 0;
      t.phase = "prefill";
      t.phaseDetail = ev.detail || tr("proc.phaseSending");
      t.phaseStartedAtMs = Date.now();
      if (t.stageId === "proofread" && t.batchTotal > 0) {
        const remBatches = Math.max(1, t.batchTotal - t.batchIdx + 1);
        const batchSpan = Math.min(18, Math.max(0.4, (98 - t.basePctExact) / remBatches));
        t.nextBatchPctExact = Math.min(98.5, t.basePctExact + batchSpan);
      } else {
        t.nextBatchPctExact = Math.min(99, t.basePctExact + 4);
      }
      const phrase = $("proc-human-phrase").dataset.phrase || ev.stage_label || tr("proc.processingTextWord");
      $("proc-human-phrase").textContent = `${phrase} · ${formatPctDisplay(t.displayPctExact, state.lastPct || 0)}`;
      if (!ev.item_id || state.activeId === ev.item_id) {
        $("tel-title").textContent = `${cur ? (cur.book_title || cur.name) + " · " : ""}${phrase}`;
        $("live-batch-text").textContent = tr("proc.liveBatchText", { label: ev.stage_label, idx: ev.batch_idx, total: ev.batch_total, detail: ev.detail ? ` — ${ev.detail}` : "" });
      }
      scheduleProcTelemetryRender();
    } else if (ev.type === "batch_done") {
      if (ev.item_id && state.runItemId && ev.item_id !== state.runItemId) continue;
      const t = state.procTelemetry || (state.procTelemetry = createEmptyProcTelemetry());
      const itemsDoneVal = ev.items_done != null ? ev.items_done : ev.paragraphs_done;
      const itemsTotalVal = ev.items_total != null ? ev.items_total : ev.paragraphs_total;
      if (itemsDoneVal != null) t.itemsDone = Number(itemsDoneVal);
      if (itemsTotalVal != null) t.itemsTotal = Number(itemsTotalVal);
      if (ev.item_unit) t.itemUnit = String(ev.item_unit);
      const scopeVal = ev.scope_label != null ? ev.scope_label : ev.chapter;
      if (scopeVal) t.scopeLabel = String(scopeVal);
      if (ev.paragraphs_done != null) t.parasDone = Number(ev.paragraphs_done);
      else if (itemsDoneVal != null && t.stageId === "proofread") t.parasDone = Number(itemsDoneVal);
      if (ev.paragraphs_total != null) t.parasTotal = Number(ev.paragraphs_total);
      else if (itemsTotalVal != null && t.stageId === "proofread") t.parasTotal = Number(itemsTotalVal);
      if (ev.chapter) t.chapter = String(ev.chapter);
      else if (scopeVal) t.chapter = String(scopeVal);
      t.tokPerSec = 0;
      t.tokens = 0;
      t.reqElapsedSec = 0;
      t.phase = "idle";
      t.phaseDetail = tr("proc.processingResults");
      t.phaseStartedAtMs = Date.now();
      scheduleProcTelemetryRender();
    } else if (ev.type === "ai_phase") {
      {
        const pauseId = ev.item_id || state.runItemId;
        if (pauseId) {
          const limited = String(ev.phase || "") === "retry" && isRateLimitDetail(ev.detail);
          if (limited !== state.rateLimitIds.has(pauseId)) {
            if (limited) state.rateLimitIds.add(pauseId); else state.rateLimitIds.delete(pauseId);
            needQueueRender = true;
          }
        }
      }
      if (ev.item_id && state.runItemId && ev.item_id !== state.runItemId) continue;
      const t = state.procTelemetry || (state.procTelemetry = createEmptyProcTelemetry());
      t.phase = String(ev.phase || "prefill");
      t.phaseDetail = String(ev.detail || "");
      t.phaseStartedAtMs = Date.now();
      t.tokens = 0;
      t.tokPerSec = 0;
      t.reqElapsedSec = 0;
      scheduleProcTelemetryRender();
    } else if (ev.type === "stream") {
      {
        const pauseId = ev.item_id || state.runItemId;
        if (pauseId && state.rateLimitIds.delete(pauseId)) needQueueRender = true;
      }
      if (ev.item_id && state.runItemId && ev.item_id !== state.runItemId) continue;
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
          if (!ev.item_id || state.activeId === ev.item_id) {
            $("tel-progress-bar").style.width = barW;
          }
          const roundPct = Math.round(t.displayPctExact);
          if (roundPct > state.lastPct) {
            state.lastPct = roundPct;
            updateQueueRunningPct(state.lastPct, ev.item_id || state.runItemId);
            applyRunButtonPct();
          }
          const phrase = $("proc-human-phrase").dataset.phrase || tr("proc.processingWord");
          const pctStr = formatPctDisplay(t.displayPctExact, state.lastPct);
          $("proc-human-phrase").textContent = `${phrase} · ${pctStr}`;
          if (!ev.item_id || state.activeId === ev.item_id) {
            $("tel-pct").textContent = pctStr;
          }
        }
      }
      scheduleProcTelemetryRender();
    } else if (ev.type === "progress") {
      if (Array.isArray(ev.active_run_ids)) {
        state.activeRunIds = ev.active_run_ids;
      }
      const evItemId = ev.item_id || state.runItemId || state.activeId;
      if (ev.ai_usage && evItemId) {
        const qItem = state.queue.find((x) => x.id === evItemId);
        if (qItem) qItem.ai_usage = ev.ai_usage;
        if (!state.procTelemetryById) state.procTelemetryById = Object.create(null);
        const targetTel = evItemId === (state.runItemId || state.activeId)
          ? (state.procTelemetry || (state.procTelemetry = createEmptyProcTelemetry()))
          : (state.procTelemetryById[evItemId] || (state.procTelemetryById[evItemId] = createEmptyProcTelemetry()));
        targetTel.usage = ev.ai_usage;
      }
      if (ev.item_id && state.runItemId && ev.item_id !== state.runItemId) {
        const qItem = state.queue.find((x) => x.id === ev.item_id);
        if (qItem && ev.pct != null) {
          qItem.item_pct = Math.max(Number(qItem.item_pct || 0), Math.round(Number(ev.pct) || 0));
          needQueueRender = true;
        }
        if (ev.run_pct != null) state.runPctServer = monotonicPct(state.runPctServer || 0, ev.run_pct);
        continue;
      }
      const isResumeEvent = ev.resumed === true
        || Array.isArray(ev.completed_stages)
        || (ev.stage_states && typeof ev.stage_states === "object")
        || Array.isArray(ev.edits)
        || ev.resume_pct != null;
      if (isResumeEvent) {
        restoreResumePayload(ev, { itemId: ev.item_id || state.activeId });
      }
      const pct = ev.pct || 0;
      const exactRaw = ev.pct_exact != null ? Number(ev.pct_exact) : Number(pct);
      const resumeRaw = ev.resume_pct != null ? Number(ev.resume_pct) : 0;
      const exact = Math.max(
        Number.isFinite(exactRaw) ? exactRaw : 0,
        Number.isFinite(resumeRaw) ? resumeRaw : 0
      );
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
      if (!ev.item_id || state.activeId === ev.item_id) {
        $("tel-progress-bar").style.width = barW;
        $("tel-pct").textContent = pctStr;
      }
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
        state.etaText = ev.eta_text || tr("proc.etaCalc");
      }
      tickRunClock();
      const phrase = $("proc-human-phrase").dataset.phrase || tr("proc.processingWord");
      $("proc-human-phrase").textContent = `${phrase} · ${pctStr}`;
      if (ev.run_pct != null) state.runPctServer = monotonicPct(state.runPctServer || 0, ev.run_pct);
      updateQueueRunningPct(state.lastPct, ev.item_id || state.runItemId);
      applyRunButtonPct();
    } else if (ev.type === "edit") {
      if (ev.item_id && state.runItemId && ev.item_id !== state.runItemId) {
        if (!state.runPreviewsById) state.runPreviewsById = Object.create(null);
        if (!state.procTelemetryById) state.procTelemetryById = Object.create(null);
        let bgPv = state.runPreviewsById[ev.item_id];
        if (!bgPv) {
          bgPv = { ok: true, id: ev.item_id, edits: [], metadata: {} };
          state.runPreviewsById[ev.item_id] = bgPv;
        }
        const card = ev.card || null;
        if (card) {
          const key = editStableKey(card);
          const keySet = ensureEditKeySet(bgPv);
          const dup = Boolean(key) && keySet.has(key);
          if (!dup) {
            bgPv.edits.push(card);
            if (key) keySet.add(key);
            const bgTel = state.procTelemetryById[ev.item_id] || (state.procTelemetryById[ev.item_id] = createEmptyProcTelemetry());
            if (card.decision === "pending") bgTel.reviewCount = Number(bgTel.reviewCount || 0) + 1;
            else if (card.decision !== "rejected") bgTel.acceptedCount = Number(bgTel.acceptedCount || 0) + 1;
            bgTel.lastEdit = card;
          }
        }
        continue;
      }
      if (!state.procTelemetry) state.procTelemetry = createEmptyProcTelemetry();
      const t = state.procTelemetry;
      if (!t.liveGroupCounts) t.liveGroupCounts = Object.create(null);
      const card = ev.card || null;
      const runId = state.runItemId || state.activeId;
      let isDuplicate = false;
      if (ev.item_id === runId) {
        if (!state.runPreview || state.runPreview.id !== ev.item_id) {
          state.runPreview = { ok: true, id: ev.item_id, edits: [], metadata: {} };
        }
        if (!Array.isArray(state.runPreview.edits)) {
          state.runPreview.edits = [];
          resetPreviewEditCaches(state.runPreview);
        }
        if (card) {
          const key = editStableKey(card);
          const keySet = ensureEditKeySet(state.runPreview);
          isDuplicate = Boolean(key) && keySet.has(key);
          if (!isDuplicate) {
            state.runPreview.edits.push(card);
            if (key) {
              keySet.add(key);
              if (state.runPreview._editKeyIndex instanceof Map) {
                state.runPreview._editKeyIndex.set(key, state.runPreview.edits.length - 1);
              }
            }
            state.runPreview._editCountsCache = null;
            state.runPreview._editGroupCache = null;
          }
        }
        if (state.activeId === runId && !state.libraryOpen) {
          state.activePreview = state.runPreview;
        }
      }
      if (card && !isDuplicate) {
        if (card.decision === "pending") t.reviewCount = Number(t.reviewCount || 0) + 1;
        else if (card.decision !== "rejected") t.acceptedCount = Number(t.acceptedCount || 0) + 1;
        const lbl = card.group_label || KIND_LABELS[card.kind] || tr("rev.kindEdit");
        t.liveGroupCounts[lbl] = (t.liveGroupCounts[lbl] || 0) + 1;
      }
      if (ev.item_id === runId && state.activeId === runId && !state.libraryOpen) {
        if ($("proc-live-badge")) {
          $("proc-live-badge").textContent = String(
            state.runPreview && Array.isArray(state.runPreview.edits)
              ? state.runPreview.edits.length
              : 0
          );
        }
        if (!state.running) needEditsRender = true;
        if (state.procView === "live") scheduleLivePreviewRender();
      }
      if (card && !isDuplicate) t.lastEdit = card;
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
        syncResumePreviewDisplay(ev.preview, ev.item_id);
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
      const usageObj = {
        prompt_tokens: Number(ev.prompt_tokens || 0),
        completion_tokens: Number(ev.completion_tokens || 0),
        cached_tokens: Number(ev.cached_tokens || 0),
        reasoning_tokens: Number(ev.reasoning_tokens || 0),
        total_tokens: Number(ev.total_tokens || 0),
        cost_usd: ev.cost_usd,
        cost_source: ev.cost_source || "",
        is_local: Boolean(ev.is_local),
        estimated: Boolean(ev.estimated),
        input_per_1m: ev.input_per_1m,
        output_per_1m: ev.output_per_1m,
      };
      const uItemId = ev.item_id || state.runItemId || state.activeId;
      if (uItemId) {
        if (!state.procTelemetryById) state.procTelemetryById = Object.create(null);
        if (state.procTelemetryById[uItemId]) state.procTelemetryById[uItemId].usage = usageObj;
      }
      if (!ev.item_id || ev.item_id === (state.runItemId || state.activeId)) {
        if (!state.procTelemetry) state.procTelemetry = createEmptyProcTelemetry();
        state.procTelemetry.usage = usageObj;
        scheduleProcTelemetryRender();
      }
    } else if (ev.type === "parallel_books") {
      renderParallelEffective(ev);
    } else if (ev.type === "suggest_model_switch") {
      // Только предложение: модель не меняется и деньги не списываются без нажатия кнопки.
      const cand = Array.isArray(ev.candidates) ? ev.candidates[0] : null;
      if (cand && cand.model) {
        const text = cand.free
          ? tr("switch.suggestFree", { model: cand.name || cand.model })
          : tr("switch.suggestPaid", { model: cand.name || cand.model, cost: formatCostUsdShort(cand.cost_usd) });
        showToast(text, "warn", {
          label: tr("switch.action"),
          onClick: () => { if (api() && api().switch_model_and_retry) api().switch_model_and_retry(cand.model, ev.item_ids); },
        });
      }
    } else if (ev.type === "retry_queue") {
      const queuedIds = new Set(Array.isArray(ev.ids) ? ev.ids : []);
      for (const x of state.queue) x.retry_queued = queuedIds.has(x.id);
      needQueueRender = true;
      if (ev.cancelled === "stopped") showToast(tr("ai.retry.queueStopped"), "warn");
      else if (ev.failed) showToast(ev.failed, "warn");
    } else if (ev.type === "ai_degraded") {
      showAlert(
        ev.reason === "rate_limit"
          ? `${tr("ai.reason.rateLimit")} ${tr("ai.hint.freeLimits")}`
          : tr("proc.aiDisconnectedAlert", { msg: String(ev.message || "").replace(/[.\s]+$/, "") }),
        true,
        { kind: "ai" },
      );
    } else if (ev.type === "file_done") {
      const it = ev.item;
      const idx = state.queue.findIndex((x) => x.id === it.id);
      if (idx >= 0) state.queue[idx] = it;
      needQueueRender = true;
      updateCounters(ev.totals || {});
      const runId = state.runItemId || state.activeId;
      if (ev.preview && ev.preview.ok && it.id === runId) {
        state.runPreview = ev.preview;
        if (it.id === state.activeId && !state.libraryOpen) {
          state.activePreview = ev.preview;
          applyPreviewPayload(ev.preview);
          syncResumePreviewDisplay(ev.preview, it.id);
          needEditsRender = false;
        }
      }
      if (Array.isArray(ev.library)) {
        state.library = ev.library;
        renderLibraryShelf();
      }
    } else if (ev.type === "run_done") {
      if (ev.elapsed_sec != null && $("proc-top-timer")) {
        $("proc-top-timer").textContent = formatTimer(ev.elapsed_sec);
      }
      const doneItem = resolveActiveRunItem(ev);
      const evHasBookPct = hasBookPctField(ev);
      let pctNow;
      if (evHasBookPct) {
        pctNow = resolveBookPct(ev, state.lastPct || 0);
      } else if (doneItem && hasBookPctField(doneItem)) {
        pctNow = resolveBookPct(doneItem, state.lastPct || 0);
      } else {
        const queueFallback = ev.pct != null
          ? ev.pct
          : (ev.queue_pct != null ? ev.queue_pct : state.lastPct);
        const normalized = normalizeBookPct(queueFallback);
        pctNow = normalized != null ? normalized : (normalizeBookPct(state.lastPct) || 0);
      }
      pctNow = Math.max(0, Math.min(100, Math.round(Number(pctNow) || 0)));
      if (ev.stopped && doneItem) {
        const bookPct = evHasBookPct ? resolveBookPct(ev, pctNow) : pctNow;
        doneItem.item_pct = bookPct;
        doneItem.checkpoint_pct = bookPct;
        doneItem.progress_pct = bookPct;
        doneItem.last_pct = bookPct;
        doneItem.overall_pct = bookPct;
        needQueueRender = true;
      }
      if (!ev.stopped) {
        beginStepperBatch();
        try {
          document.querySelectorAll("#stepper .step-pill.is-active").forEach((pill) => {
            if (pill.dataset.stage) setStageState(pill.dataset.stage, "done");
          });
          setStageState("save", "done");
        } finally {
          endStepperBatch();
        }
        const runId = state.runItemId || state.activeId;
        const aq = state.queue.find((x) => x.id === runId) || state.queue.find((x) => x.id === state.activeId) || state.queue[0];
        const runPv = state.runPreview || state.activePreview;
        state.lastRunResult = {
          totals: ev.totals || {},
          usedAi: Boolean(ev.used_ai),
          providerId: ev.provider_id || "",
          model: ev.model || "",
          elapsedSec: Number(ev.elapsed_sec || 0),
          aiUsage: ev.ai_usage || (state.procTelemetry && state.procTelemetry.usage) || null,
          bookName: aq ? (aq.book_title || aq.name) : tr("bstat.bookFallback"),
          bookAuthorDisplay: aq ? (aq.book_author_display || aq.author_display || aq.book_author || "") : "",
          bookAuthor: aq ? (aq.book_author || "") : "",
          editsTotal: runPv ? (runPv.edits || []).length : 0,
          itemId: aq ? aq.id : runId,
        };
        state.workspaceForceReview = false;
      } else {
        state.lastRunResult = null;
        state.workspaceForceReview = true;
      }
      state._runResumed = false;
      state._runResumedIds = [];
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
      const booksFailed = Number(ev.books_failed || 0);
      const booksDone = Number(ev.books_done || 0);
      const booksTotal = Number(ev.books_total || 0);
      const allFailed = !ev.stopped && booksFailed > 0 && booksDone === 0;
      const someFailed = !ev.stopped && booksFailed > 0 && booksDone > 0;
      if (allFailed) {
        $("tel-dot").className = "tel-dot is-error";
        $("tel-progress-bar").style.width = `${pctNow}%`;
        $("tel-pct").textContent = `${pctNow}%`;
      }
      const runAiOc = ev.ai_outcome && typeof ev.ai_outcome === "object" ? ev.ai_outcome : null;
      const aiIncomplete = Boolean(
        !ev.stopped && !allFailed && runAiOc && (runAiOc.state === "done_no_ai" || runAiOc.state === "partial"),
      );
      if (aiIncomplete && !someFailed) {
        $("tel-dot").className = "tel-dot is-stopped";
        $("tel-pct").textContent = tr("ai.outcome.stages");
      }
      $("tel-title").textContent = ev.stopped
        ? tr("res.pausedToast", { pct: pctNow })
        : (allFailed
          ? tr("res.headlineError")
          : (someFailed
            ? tr("res.batchDoneWithErr", { done: booksDone, total: booksTotal, failed: booksFailed })
            : (aiIncomplete
              ? aiOutcomeTitle(runAiOc, ev.used_ai)
              : (ev.used_ai ? tr("res.doneWithAiLabel") : tr("res.doneNoAiLabel")))));

      const t = ev.totals || {};
      const totalN = (t.paragraphs_fixed || 0) + (t.headings_found || 0) + (t.ocr_merged || 0) + (t.broken_links_removed || 0);
      const openFolderItemId = state.activeId || (state.queue[0] && state.queue[0].id);
      const folderAction = state.queue.some(q => q.id === openFolderItemId && q.finalized && q.status === "done")
        ? { label: tr("rev.openFolder"), onClick: () => api() && api().open_item_folder(openFolderItemId) }
        : null;
      const logsAction = { label: tr("res.logs"), onClick: () => api() && api().open_logs_folder() };
      if (ev.stopped) {
        showToast(tr("res.pausedToast", { pct: pctNow }), "warn");
      } else if (allFailed) {
        showToast(
          booksFailed > 1
            ? tr("res.failedBooksToast", { books: tp("plural.books", booksFailed) })
            : tr("res.headlineError"),
          "error",
          logsAction,
        );
      } else if (someFailed) {
        showToast(
          tr("res.batchDoneFailToast", { done: booksDone, total: booksTotal, failed: booksFailed }),
          "warn",
          logsAction,
        );
      } else if (aiIncomplete) {
        const retryIds = Array.isArray(ev.retry_ai_ids) ? ev.retry_ai_ids : [];
        showAlert("", true, { retryIds, kind: "ai", parts: aiBannerParts(runAiOc) });
        showToast(aiOutcomeTitle(runAiOc, ev.used_ai), "warn", folderAction);
      } else if (ev.requested_ai && !ev.used_ai) {
        showAlert(tr("proc.typoOnlyAlert"), true);
        showToast(tr("res.doneNoAiToast", { count: totalN }), "warn", folderAction);
      } else {
        showToast(tr("res.doneToast", { count: totalN }), "ok", folderAction);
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
  setPollRate(desiredPollRate());
}
