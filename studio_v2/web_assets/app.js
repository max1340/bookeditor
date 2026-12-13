/* Клиентская логика FB2 Repair Studio v2 (WebView2) */
(() => {
  "use strict";

  const SVG_BOOK_SM = '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v20H6.5a2.5 2.5 0 0 1 0-5H20"/></svg>';
  const SVG_X_SM = '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>';
  const SVG_X_XS = '<svg viewBox="0 0 24 24" width="11" height="11" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>';
  const SVG_CHECK_XS = '<svg viewBox="0 0 24 24" width="10" height="10" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>';
  const SVG_CHECK_SM = '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>';
  const SVG_CHEVRON = '<svg class="chev-icon" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>';
  const SVG_ALERT = '<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><path d="M12 9v4"/><path d="M12 17h.01"/></svg>';
  const SVG_PLAY = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><polygon points="6 3 20 12 6 21 6 3"/></svg>';
  const SVG_SPINNER = '<svg class="spin-svg" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M21 12a9 9 0 1 1-6.219-8.56"/></svg>';

  const MAX_LOG_ENTRIES = 200;

  const state = {
    settings: {
      active_provider: "local",
      providers: {},
      base_url: "http://127.0.0.1:1337/v1",
      api_key: "",
      model: "",
      use_ai: true,
      timeout: 120,
      batch_size: 25,
      auto_connect: true,
      fast_no_think: true,
      proofread_mode: "smart",
      verify_review_edits: true,
      ai_concurrency: 1,
      save_mode: "library",
      library_dir: "",
      backup_source: true,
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
    settingsDictAutoNames: [],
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
    logDirty: false,
    rafProcTelemetry: 0,
    rafLivePreview: 0,
    rafLogs: 0,
  };

  const $ = (id) => document.getElementById(id);

  function api() {
    return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatTimer(sec) {
    const s = Math.max(0, Math.floor(sec || 0));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
  }

  function formatEtaRu(seconds) {
    if (seconds == null || !Number.isFinite(Number(seconds))) return "расчёт…";
    const sec = Math.max(0, Math.round(Number(seconds)));
    if (sec < 5) return "~менее 5 сек";
    if (sec < 60) return `~${sec} сек`;
    const mins = Math.floor(sec / 60);
    const remS = sec % 60;
    if (mins < 60) return `~${mins} мин ${String(remS).padStart(2, "0")} сек`;
    const hrs = Math.floor(mins / 60);
    const remM = mins % 60;
    return `~${hrs} ч ${String(remM).padStart(2, "0")} мин`;
  }

  function tickRunClock() {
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

  function startRunClock() {
    if (state.clockTimer) clearInterval(state.clockTimer);
    if (!state.runStartedAtMs) state.runStartedAtMs = Date.now();
    tickRunClock();
    state.clockTimer = setInterval(tickRunClock, 1000);
  }

  function stopRunClock() {
    if (state.clockTimer) {
      clearInterval(state.clockTimer);
      state.clockTimer = null;
    }
  }

  function trimLogBuffers() {
    if (state.logLines.length > MAX_LOG_ENTRIES) {
      state.logLines = state.logLines.slice(-MAX_LOG_ENTRIES);
    }
    if (state.logEntries.length > MAX_LOG_ENTRIES) {
      state.logEntries = state.logEntries.slice(-MAX_LOG_ENTRIES);
    }
  }

  function cancelScheduledRenders() {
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

  function scheduleProcTelemetryRender() {
    if (state.rafProcTelemetry) return;
    state.rafProcTelemetry = requestAnimationFrame(() => {
      state.rafProcTelemetry = 0;
      renderProcTelemetry();
    });
  }

  function scheduleLivePreviewRender() {
    if (state.rafLivePreview) return;
    state.rafLivePreview = requestAnimationFrame(() => {
      state.rafLivePreview = 0;
      if (state.procView === "live") renderProcLivePreview();
    });
  }

  function scheduleLogsRender() {
    if (state.rafLogs) return;
    state.rafLogs = requestAnimationFrame(() => {
      state.rafLogs = 0;
      state.logDirty = false;
      renderLogs();
    });
  }

  function createEmptyProcTelemetry() {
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

  function resetProcTelemetry(keepOverallPct = false) {
    const prevBase = keepOverallPct && state.procTelemetry ? state.procTelemetry.basePctExact : 0;
    const prevDisp = keepOverallPct && state.procTelemetry ? state.procTelemetry.displayPctExact : 0;
    const prevUsage = keepOverallPct && state.procTelemetry ? state.procTelemetry.usage : null;
    const fresh = createEmptyProcTelemetry();
    fresh.basePctExact = prevBase;
    fresh.displayPctExact = prevDisp;
    fresh.usage = prevUsage;
    state.procTelemetry = fresh;
  }

  function formatSpacedInt(n) {
    const v = Math.max(0, Math.round(Number(n) || 0));
    return v.toLocaleString("ru-RU");
  }

  function formatTokensCompact(n) {
    const v = Math.max(0, Math.round(Number(n) || 0));
    if (v < 1000) return String(v);
    if (v < 1000000) {
      const k = v / 1000;
      const s = v >= 10000 ? k.toFixed(0) : k.toFixed(1).replace(/\.0$/, "");
      return `${s}k`;
    }
    return `${(v / 1000000).toFixed(2).replace(/\.?0+$/, "")}M`;
  }

  function formatCostUsdShort(costUsd, isLocal = false) {
    if (isLocal) return "$0.00";
    if (costUsd == null || Number.isNaN(Number(costUsd))) return "";
    const v = Number(costUsd);
    if (v <= 0) return "$0.00";
    if (v < 0.0001) return "<$0.0001";
    if (v < 0.01) return `$${v.toFixed(4)}`;
    if (v < 0.10) return `$${v.toFixed(3)}`;
    return `$${v.toFixed(2)}`;
  }

  function formatRateNumber(val) {
    const v = Number(val);
    if (!Number.isFinite(v)) return "";
    if (v === 0) return "0";
    if (v < 0.1) return v.toFixed(3).replace(/0+$/, "").replace(/\.$/, "");
    return v.toFixed(2).replace(/0+$/, "").replace(/\.$/, "");
  }

  function formatPriceRateRu(pricing) {
    if (!pricing) return "Тариф не определён — после запуска покажем расход токенов";
    if (pricing.is_local) return "Локально · бесплатно ($0.00 / 1M)";
    const inR = pricing.input_per_1m;
    const outR = pricing.output_per_1m;
    if (inR == null || outR == null) return "Тариф неизвестен — покажем расход токенов";
    if (Number(inR) === 0 && Number(outR) === 0) return "Бесплатный тариф · $0.00 / 1M";
    return `Тариф: $${formatRateNumber(inR)} вход / $${formatRateNumber(outR)} выход за 1M токенов`;
  }

  function formatUsageInline(u) {
    if (!u || !Number(u.total_tokens || 0)) return "";
    const tokStr = formatTokensCompact(u.total_tokens);
    const costStr = formatCostUsdShort(u.cost_usd, Boolean(u.is_local));
    if (!costStr) return `${tokStr} ток`;
    const prefix = u.estimated && !u.is_local ? "~" : "";
    return `${tokStr} ток · ${prefix}${costStr}`;
  }

  function formatUsageDetailedRu(u) {
    if (!u || !Number(u.total_tokens || 0)) return "Ожидание первого ответа…";
    const parts = [
      `Вход ${formatTokensCompact(u.prompt_tokens || 0)}`,
      `Выход ${formatTokensCompact(u.completion_tokens || 0)}`,
    ];
    if (Number(u.cached_tokens || 0) > 0) {
      parts.push(`Кэш ${formatTokensCompact(u.cached_tokens)}`);
    }
    if (Number(u.reasoning_tokens || 0) > 0) {
      parts.push(`Рассуждения ${formatTokensCompact(u.reasoning_tokens)}`);
    }
    const costStr = u.is_local
      ? "$0.00 (локально)"
      : (formatCostUsdShort(u.cost_usd, false) || "тариф неизвестен");
    const prefix = u.estimated && !u.is_local && u.cost_usd != null ? "~" : "";
    parts.push(`${prefix}${costStr}`);
    return parts.join(" · ");
  }

  function formatPctDisplay(pctExact, pctInt) {
    const t = state.procTelemetry || createEmptyProcTelemetry();
    const val = pctExact != null ? Number(pctExact) : Number(pctInt || 0);
    if (t.batchTotal >= 8 && val > 0 && val < 99.95) {
      return `${val.toFixed(1)}%`;
    }
    return `${Math.round(pctInt != null ? Number(pctInt) : val)}%`;
  }

  function getLiveEditCounts() {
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

  function renderProcTelemetry() {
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
      const spd = Number(t.tokPerSec || 0).toFixed(1);
      phaseLine = `Ответ: ${formatSpacedInt(t.tokens)} ток · ${spd} ток/с · ${reqSec} с`;
      reqCellText = `Генерация · ${formatSpacedInt(t.tokens)} ток · ${spd} ток/с · ${reqSec} с`;
    } else if (t.phase === "thinking") {
      const spd = Number(t.tokPerSec || 0).toFixed(1);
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
        if (t.guardRejected > 0) parts.push(`<span>${formatSpacedInt(t.guardRejected)} защита</span>`);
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
          const meta = [ed.chapter, ed.reason || ed.summary].filter(Boolean).join(" · ");
          lastBtn.classList.remove("hidden");
          lastBtn.innerHTML = `
            <div class="proc-last-edit-top">
              <span class="proc-last-meta" title="${escapeHtml(meta)}"><strong>Последняя находка</strong>${meta ? ` · ${escapeHtml(meta)}` : ""}</span>
              <span class="proc-last-live-link">Лайв →</span>
            </div>
            <div class="proc-last-edit-diff">
              <span class="proc-last-before" title="${escapeHtml(sb)}">${escapeHtml(sb)}</span>
              <span class="proc-last-arrow" aria-hidden="true">→</span>
              <span class="proc-last-after" title="${escapeHtml(sa)}">${escapeHtml(sa)}</span>
            </div>`;
        } else {
          lastBtn.classList.add("hidden");
          lastBtn.innerHTML = "";
        }
      }
    }
  }

  function formatFileSize(bytes) {
    const b = Number(bytes || 0);
    if (!b || b < 0) return "";
    if (b < 1024) return `${b} Б`;
    if (b < 1024 * 1024) return `${Math.round(b / 1024)} КБ`;
    return `${(b / (1024 * 1024)).toFixed(1)} МБ`;
  }

  function formatShortModelName(raw) {
    const s = String(raw || "").trim();
    if (!s) return "Подключено";
    let tail = s.includes("/") ? s.split("/").pop() : s;
    tail = tail
      .replace(/-(?:A\d+B|AD|IQ\d+\w*|Q\d+\w*|GGUF|Instruct|Chat|Preview|FP\d+|BF\d+)$/i, "")
      .replace(/-(?:A\d+B|AD|IQ\d+\w*|Q\d+\w*|GGUF|Instruct|Chat)(?=-|$)/gi, "")
      .replace(/-(\d+[bB])$/, " $1")
      .trim();
    if (!tail) tail = s.split("/").pop() || s;
    return tail.length > 22 ? tail.slice(0, 20) + "…" : tail;
  }

  function updateTabIndicator() {
    const isSub = state.activeTab === "xml" || state.activeTab === "log";
    if ($("review-main-nav")) $("review-main-nav").classList.toggle("hidden", isSub);
    if ($("subview-back-bar")) $("subview-back-bar").classList.toggle("hidden", !isSub);
    if ($("subview-title") && isSub) {
      $("subview-title").textContent = state.activeTab === "xml" ? "Код книги (XML)" : "Журнал работы";
    }
  }

  function computeBookInitials(title, author, fallbackName) {
    const src = String(title || author || fallbackName || "К").replace(/[«»"'()[\]._-]+/g, " ").trim();
    const words = src.split(/\s+/).filter(Boolean);
    if (words.length >= 2) {
      return (words[0][0] + words[1][0]).toUpperCase();
    }
    return (words[0] || "К").slice(0, 2).toUpperCase();
  }

  function renderCoverTileHtml(item) {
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

  function humanStagePhrase(stageId) {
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

  function setProcView(view) {
    state.procView = view === "live" ? "live" : "card";
    document.querySelectorAll("#proc-view-switch [data-proc-view]").forEach((b) => {
      b.classList.toggle("is-active", b.dataset.procView === state.procView);
    });
    $("proc-card-view").classList.toggle("hidden", state.procView !== "card");
    $("proc-live-view").classList.toggle("hidden", state.procView !== "live");
    if (state.procView === "live") renderProcLivePreview();
  }

  function renderProcLivePreview() {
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

  function pluralRu(n, one, few, many) {
    const abs = Math.abs(Math.trunc(Number(n) || 0));
    const mod100 = abs % 100;
    const mod10 = abs % 10;
    if (mod100 >= 11 && mod100 <= 14) return many;
    if (mod10 === 1) return one;
    if (mod10 >= 2 && mod10 <= 4) return few;
    return many;
  }

  function renderResultScreen() {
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

  function applyPreset(presetId, syncCheckboxes = true) {
    const clean = (presetId === "full" || presetId === "typo" || presetId === "custom") ? presetId : "fast";
    state.preset = clean;
    document.querySelectorAll("[data-preset]").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.preset === clean);
    });
    if ($("preset-custom-badge")) {
      $("preset-custom-badge").classList.toggle("hidden", clean !== "custom");
    }
    if (!syncCheckboxes || clean === "custom") return;

    if (clean === "typo") {
      $("chk-use-ai").checked = false;
      $("chk-encoding").checked = true;
      $("chk-structure").checked = true;
      $("chk-typography").checked = true;
    } else if (clean === "full") {
      $("chk-use-ai").checked = true;
      $("chk-encoding").checked = true;
      $("chk-structure").checked = true;
      $("chk-typography").checked = true;
      $("chk-ai-meta").checked = true;
      $("chk-ai-headings").checked = true;
      $("chk-ai-ocr").checked = true;
      $("chk-ai-proofread").checked = true;
      setProofreadMode("full", false);
    } else {
      $("chk-use-ai").checked = true;
      $("chk-encoding").checked = true;
      $("chk-structure").checked = true;
      $("chk-typography").checked = true;
      $("chk-ai-meta").checked = true;
      $("chk-ai-headings").checked = true;
      $("chk-ai-ocr").checked = false;
      $("chk-ai-proofread").checked = true;
      setProofreadMode("smart", false);
    }
    state.settings.use_ai = $("chk-use-ai").checked;
    renderHeaderAiStatus();
    syncIdleStepper();
    if (api()) {
      api().save_settings({
        use_ai: state.settings.use_ai,
        proofread_mode: state.settings.proofread_mode,
      });
    }
  }

  function updateRunButtonLabel() {
    if (state.running) return;
    const activeQ = state.queue.find((x) => x.id === state.activeId)
      || state.queue.find((x) => x.status === "stopped" || x.has_checkpoint)
      || state.queue[0];
    if (activeQ && (activeQ.status === "stopped" || activeQ.has_checkpoint)) {
      const pct = Math.max(0, Math.min(99, Number(activeQ.checkpoint_pct || 0)));
      $("btn-run-label").textContent = pct > 0 ? `Продолжить с ${pct}%` : "Продолжить обработку";
    } else {
      $("btn-run-label").textContent = "Запустить обработку";
    }
  }

  function setSaveMode(mode, persist = false) {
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

  function updateLibraryDirLabels() {
    const full = String((state.settings && state.settings.library_dir) || "").trim();
    if ($("set-library-dir") && document.activeElement !== $("set-library-dir")) {
      $("set-library-dir").value = full;
    }
  }

  function formatLibDate(isoStr) {
    if (!isoStr) return "";
    const d = new Date(isoStr);
    if (Number.isNaN(d.getTime())) return "";
    const dd = String(d.getDate()).padStart(2, "0");
    const mm = String(d.getMonth() + 1).padStart(2, "0");
    const yyyy = d.getFullYear();
    return `${dd}.${mm}.${yyyy}`;
  }

  async function refreshLibraryQuiet() {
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

  async function pickLibraryDir() {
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

  function renderLibraryCardHtml(e) {
    const coverHtml = e.cover_url
      ? `<img src="${escapeHtml(e.cover_url)}" alt="">`
      : `<span>${escapeHtml(computeBookInitials(e.title, e.author, e.source_path))}</span>${e.ext ? `<span class="lib-cover-ext">${escapeHtml(String(e.ext).toUpperCase())}</span>` : ""}`;
    const metaParts = [
      String(e.ext || "").toUpperCase(),
      formatFileSize(e.size_bytes),
      formatLibDate(e.updated_at),
    ].filter(Boolean);
    const pct = Math.max(0, Math.min(100, Math.round(Number(e.checkpoint_pct || 0))));
    const pendingN = Number(e.pending_review_count || 0);
    const acceptedN = Number(e.accepted_count || 0);

    const badges = [];
    if (e.status === "done") {
      badges.push('<span class="lib-status-pill is-done">Готово</span>');
    } else if (e.status === "error") {
      badges.push('<span class="lib-status-pill is-err">Ошибка</span>');
    } else {
      badges.push(`<span class="lib-status-pill is-warn">На паузе · ${pct}%</span>`);
    }
    if (pendingN > 0) {
      badges.push(`<span class="lib-status-pill is-warn">Проверьте: ${pendingN}</span>`);
    } else if (acceptedN > 0) {
      badges.push(`<span class="lib-status-pill">Правок: ${acceptedN}</span>`);
    }
    if (e.backup_exists) {
      badges.push('<span class="lib-status-pill" title="Исходный файл сохранён в папке backup">Бекап</span>');
    }
    if (e.ai_usage && Number(e.ai_usage.total_tokens || 0) > 0 && !e.ai_usage.is_local && e.ai_usage.cost_usd != null) {
      badges.push(
        `<span class="lib-status-pill" title="${escapeHtml(formatUsageDetailedRu(e.ai_usage))}">${escapeHtml(formatCostUsdShort(e.ai_usage.cost_usd, false))}</span>`
      );
    }
    if (e.missing_files) {
      badges.push('<span class="lib-status-pill is-err" title="Книга не найдена по прежнему пути">Файл не найден</span>');
    }

    let openLabel = "Открыть правки";
    if (e.status !== "done" && e.has_checkpoint) {
      openLabel = `Продолжить · ${pct}%`;
    } else if (pendingN > 0) {
      openLabel = `Проверить (${pendingN})`;
    }

    return `
      <article class="lib-card" data-lib-id="${escapeHtml(e.id)}">
        <div class="lib-card-top">
          <div class="lib-card-cover" aria-hidden="true">${coverHtml}</div>
          <div class="lib-card-info">
            <h3 class="lib-card-title" title="${escapeHtml(e.title || "")}">${escapeHtml(e.title || "Без названия")}</h3>
            <div class="lib-card-meta">${escapeHtml(metaParts.join(" · "))}</div>
            <div class="lib-card-badges">${badges.join("")}</div>
          </div>
        </div>
        <div class="lib-card-actions">
          <button class="btn btn-primary btn-xs btn-lib-main" type="button" data-lib-action="open">${escapeHtml(openLabel)}</button>
          <button class="btn btn-secondary btn-xs" type="button" data-lib-action="folder" title="Открыть папку конкретной книги">Папка книги</button>
          <button class="btn btn-ghost btn-xs" type="button" data-lib-action="file" title="Открыть файл книги">Файл</button>
          <button class="btn btn-ghost btn-xs lib-card-stats" type="button" data-lib-action="stats" aria-label="Статистика обработки" title="Статистика обработки">
            <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M3 3v18h18"/><path d="M7 16v-5"/><path d="M12 16V7"/><path d="M17 16v-8"/>
            </svg>
          </button>
          <button class="btn btn-ghost btn-xs lib-card-remove" type="button" data-lib-action="remove" aria-label="Убрать с полки" title="Убрать с полки (файлы на диске не удаляются)">×</button>
        </div>
      </article>
    `;
  }

  function renderLibraryShelf() {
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
      if (item.status === "done") cntDone += 1;
      else cntStopped += 1;
      if (Number(item.pending_review_count || 0) > 0) cntReview += 1;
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
      if (state.libFilter === "done" && e.status !== "done") return false;
      if (state.libFilter === "stopped" && e.status === "done") return false;
      if (state.libFilter === "review" && Number(e.pending_review_count || 0) <= 0) return false;
      if (q) {
        const hay = `${e.title || ""} ${e.author || ""} ${e.source_path || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    if (!filtered.length) {
      grid.innerHTML = '<div class="lib-empty-filtered">Книги не найдены. Измените фильтр или поисковый запрос.</div>';
      return;
    }

    if (state.libGrouping === "recent") {
      const sorted = [...filtered].sort((a, b) => String(b.updated_at || "").localeCompare(String(a.updated_at || "")));
      grid.innerHTML = `<div class="lib-cards-grid">${sorted.map(renderLibraryCardHtml).join("")}</div>`;
      return;
    }

    const groups = new Map();
    for (const item of filtered) {
      const author = String(item.author || "").trim() || "Без автора";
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
              <svg class="lib-author-chev" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>
              <span>${escapeHtml(author)}</span>
            </span>
            <span class="lib-author-count">${groupItems.length}</span>
          </button>
          <div class="lib-cards-grid">${groupItems.map(renderLibraryCardHtml).join("")}</div>
        </div>
      `;
    }).join("");
  }

  async function openLibraryBook(entryId) {
    if (!api() || !api().open_from_library || !entryId) return;
    if (state.running) {
      showToast("Дождитесь завершения обработки", "info");
      return;
    }
    const res = await api().open_from_library(entryId);
    if (!res || !res.ok) {
      showToast((res && res.message) || "Не удалось открыть книгу из библиотеки", "warn");
      await refreshLibraryQuiet();
      return;
    }
    state.libraryOpen = false;
    state.queue = res.queue || [];
    state.activeId = res.active_id || null;
    state.lastRunResult = null;
    state.workspaceForceReview = true;
    state.collapsedChapters.clear();
    state.editsVisibleLimit = 50;
    renderQueue();
    if (res.preview && res.preview.ok) {
      applyPreviewPayload(res.preview);
    } else {
      clearPreview(false);
    }
    switchTab("edits");
    updateRunButtonLabel();
    updateWorkspaceVisibility();
    syncActiveBookHeader();
    showToast(res.open_mode === "resume" ? "Книга открыта — можно продолжить" : "Открыто из библиотеки", "ok");
  }

  function updateWorkspaceVisibility() {
    const hasBooks = state.queue.length > 0 || Boolean(state.activePreview);
    const activeQ = state.queue.find((x) => x.id === state.activeId);
    let mode = "empty";
    if (!state.running && state.libraryOpen) {
      mode = "empty";
    } else if (!hasBooks) {
      mode = "empty";
    } else if (state.running) {
      mode = "processing";
    } else if (!state.workspaceForceReview && state.lastRunResult && (!activeQ || !state.lastRunResult.itemId || state.lastRunResult.itemId === activeQ.id)) {
      mode = "result";
    } else if (!state.workspaceForceReview && activeQ && activeQ.status === "done" && state.activePreview && state.activePreview.id === activeQ.id) {
      mode = "result";
    } else {
      mode = "review";
    }

    $("workspace-empty-hero").classList.toggle("hidden", mode !== "empty");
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
  }

  function syncActiveBookHeader() {
    if (state.running) {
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
    // У кнопки сохранения постоянное место в панели: состав панели не «прыгает».
    saveBtn.classList.remove("hidden");
    saveBtn.disabled = !canSave || !activeQ || state.running;
    saveBtn.setAttribute("aria-disabled", String(saveBtn.disabled));
    saveBtn.classList.toggle("btn-primary", canSave && (unsaved || !pv));
    saveBtn.classList.toggle("btn-secondary", !unsaved && Boolean(pv));
    saveBtn.classList.toggle("is-dirty", unsaved);
    saveBtn.textContent = unsaved
      ? "● Сохранить"
      : (pv && canSave ? "Сохранено ✓" : "Сохранить");
    saveBtn.title = !canSave
      ? "Сначала запустите обработку книги"
      : (unsaved ? "Есть правки, которых ещё нет в файле" : "Все правки записаны в файл");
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
      const usedAi = Boolean(activeQ.stats && activeQ.stats.used_ai);
      $("telemetry-strip").classList.remove("hidden");
      $("tel-dot").className = "tel-dot is-done";
      $("tel-title").textContent = usedAi ? "Готово (обработано с ИИ)" : "Готово (базовая очистка)";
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

  function showToast(text, kind = "info", action = null) {
    const stack = $("toast-stack");
    const el = document.createElement("div");
    el.className = `toast ${kind === "ok" ? "is-ok" : kind === "warn" ? "is-warn" : ""}`;
    const msg = document.createElement("span");
    msg.className = "toast-msg";
    msg.textContent = text;
    el.appendChild(msg);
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
    stack.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transform = "translateY(6px)";
      el.style.transition = "all 180ms ease-out";
      setTimeout(() => el.remove(), 200);
    }, action ? 6500 : 4200);
  }

  function showAlert(text, showSettingsBtn = true) {
    $("alert-text").textContent = text;
    $("btn-alert-settings").classList.toggle("hidden", !showSettingsBtn);
    $("alert-banner").classList.remove("hidden");
  }

  function hideAlert() {
    $("alert-banner").classList.add("hidden");
  }

  // Подсветка XML-синтаксиса (монохромная, быстрая)
  function highlightXml(xml) {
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

  function syncTaskControlsUI() {
    const useAi = $("chk-use-ai").checked;
    $("tasks-ai-group").classList.toggle("is-ai-off", !useAi);
    const prEnabled = useAi && $("chk-ai-proofread").checked;
    $("proofread-mode-row").classList.toggle("is-dimmed", !prEnabled);
  }

  function setProofreadMode(mode, saveToBackend = false) {
    const clean = mode === "full" ? "full" : "smart";
    state.settings.proofread_mode = clean;
    document.querySelectorAll("#proofread-mode-row [data-pr-mode]").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.prMode === clean);
    });
    if (saveToBackend && api()) {
      api().save_settings({ proofread_mode: clean });
    }
  }

  const FALLBACK_PROVIDER_DEFS = [
    {
      id: "local",
      label: "Локальный",
      title: "Локальный сервер",
      default_url: "http://127.0.0.1:1337/v1",
      is_local: true,
      requires_key: false,
      key_hint: "Для локального запуска ключ обычно не нужен (бесплатно).",
      description: "Atomic Chat, LM Studio, Ollama на вашем ПК.",
    },
    {
      id: "openrouter",
      label: "OpenRouter",
      title: "OpenRouter",
      default_url: "https://openrouter.ai/api/v1",
      is_local: false,
      requires_key: true,
      key_hint: "Ключ API с openrouter.ai/keys. Цены подтягиваются автоматически.",
      description: "Gemini, Claude, GPT, DeepSeek и бесплатные модели.",
    },
    {
      id: "google",
      label: "Google Gemini",
      title: "Google Gemini API",
      default_url: "https://generativelanguage.googleapis.com/v1beta/openai",
      is_local: false,
      requires_key: true,
      key_hint: "Ключ из Google AI Studio (aistudio.google.com/apikey).",
      description: "Прямой API Google AI Studio (Gemini Flash / Pro).",
    },
    {
      id: "custom",
      label: "Свой API",
      title: "Свой OpenAI-совместимый API",
      default_url: "https://api.openai.com/v1",
      is_local: false,
      requires_key: false,
      key_hint: "API-ключ вашего OpenAI-совместимого провайдера.",
      description: "OpenAI, DeepSeek, Groq, Together и другие API.",
    },
  ];

  function getProviderDefs() {
    return Array.isArray(state.providerDefs) && state.providerDefs.length
      ? state.providerDefs
      : FALLBACK_PROVIDER_DEFS;
  }

  function getProviderDef(pid) {
    const clean = String(pid || "local").toLowerCase();
    return getProviderDefs().find((p) => p.id === clean) || FALLBACK_PROVIDER_DEFS[0];
  }

  function getProviderSlot(pid) {
    const clean = String(pid || "local").toLowerCase();
    const pdef = getProviderDef(clean);
    const provs = (state.settings && state.settings.providers) || {};
    const slot = provs[clean] || {};
    const activePid = String((state.settings && state.settings.active_provider) || "local").toLowerCase();
    let cache = Array.isArray(slot.models_cache) ? slot.models_cache : [];
    if (!cache.length && clean === activePid) {
      if (Array.isArray(state.modelsMeta) && state.modelsMeta.length) {
        cache = state.modelsMeta;
      } else if (Array.isArray(state.models) && state.models.length) {
        cache = state.models.map((id) => ({
          id,
          name: id,
          input_per_1m: pdef.is_local ? 0 : null,
          output_per_1m: pdef.is_local ? 0 : null,
          is_local: Boolean(pdef.is_local),
          price_source: pdef.is_local ? "local" : "unknown",
        }));
      }
    }
    return {
      base_url: slot.base_url || (clean === activePid ? state.settings.base_url : "") || pdef.default_url,
      api_key: slot.api_key != null ? slot.api_key : (clean === activePid ? (state.settings.api_key || "") : ""),
      model: slot.model || (clean === activePid ? (state.settings.model || "") : ""),
      models_cache: cache,
    };
  }

  function resolveClientPricing(pid, modelId) {
    const cleanPid = String(pid || "local").toLowerCase();
    const pdef = getProviderDef(cleanPid);
    if (pdef.is_local) {
      return { input_per_1m: 0, output_per_1m: 0, is_local: true, price_source: "local" };
    }
    const slot = getProviderSlot(cleanPid);
    const item = (slot.models_cache || []).find((m) => m.id === modelId);
    if (item && item.input_per_1m != null && item.output_per_1m != null) {
      return {
        input_per_1m: item.input_per_1m,
        output_per_1m: item.output_per_1m,
        is_local: false,
        price_source: item.price_source || "api",
      };
    }
    const activePid = String((state.settings && state.settings.active_provider) || "local").toLowerCase();
    if (cleanPid === activePid && state.activePricing && state.settings.model === modelId) {
      return state.activePricing;
    }
    if (String(modelId || "").toLowerCase().endsWith(":free")) {
      return { input_per_1m: 0, output_per_1m: 0, is_local: false, price_source: "catalog" };
    }
    return { input_per_1m: null, output_per_1m: null, is_local: false, price_source: "unknown" };
  }

  function formatCompactPriceTag(item, isLocal = false) {
    if (isLocal || (item && item.is_local)) return { text: "Локально", free: true };
    if (!item || item.input_per_1m == null || item.output_per_1m == null) {
      if (item && String(item.id || "").toLowerCase().endsWith(":free")) {
        return { text: "Бесплатно", free: true };
      }
      return { text: "", free: false };
    }
    if (Number(item.input_per_1m) === 0 && Number(item.output_per_1m) === 0) {
      return { text: "Бесплатно", free: true };
    }
    return {
      text: `$${formatRateNumber(item.input_per_1m)}/$${formatRateNumber(item.output_per_1m)}`,
      free: false,
    };
  }

  function formatProviderPrefix(pid) {
    const clean = String(pid || "local").toLowerCase();
    if (clean === "openrouter") return "OR";
    if (clean === "google") return "Gemini";
    if (clean === "custom") return "API";
    return "";
  }

  // Рендер статус-чипа ИИ в шапке
  function renderHeaderAiStatus() {
    const pill = $("header-ai-pill");
    const txt = $("header-ai-text");
    const useAi = $("chk-use-ai").checked;
    pill.classList.remove("is-idle", "is-ok", "is-busy", "is-warn", "is-err");

    syncTaskControlsUI();
    refreshCostEstimate();

    if (!useAi) {
      pill.classList.add("is-idle");
      txt.textContent = "ИИ выключен";
      pill.title = "Нейросеть отключена — выполняется только базовая очистка";
      return;
    }

    const c = state.connection || {};
    const activePid = String((state.settings && state.settings.active_provider) || c.provider_id || "local").toLowerCase();
    const pdef = getProviderDef(activePid);
    const fullModel = c.model || state.settings.model || "";
    const shortModel = formatShortModelName(fullModel);
    const pref = formatProviderPrefix(activePid);
    const displayModel = (pref && fullModel && !shortModel.toLowerCase().startsWith(pref.toLowerCase()))
      ? `${pref} · ${shortModel}`
      : shortModel;
    const lat = c.latency_ms != null ? `${c.latency_ms} мс` : "—";
    const pricing = resolveClientPricing(activePid, fullModel);
    const rateHint = formatPriceRateRu(pricing);

    if (c.connected && state.running) {
      pill.classList.add("is-busy");
      txt.textContent = displayModel;
      pill.title = `${pdef.title}: ${fullModel} · ${rateHint} · Нажмите для выбора модели`;
    } else if (c.connected) {
      pill.classList.add("is-ok");
      txt.textContent = displayModel;
      pill.title = `Подключено (${pdef.title}): ${fullModel} · ${rateHint} · Отклик: ${lat}`;
    } else if (c.kind === "auth") {
      pill.classList.add("is-err");
      txt.textContent = pref ? `${pref}: ключ API` : "Ошибка API-ключа";
      pill.title = `${c.message || "Неверный API-ключ"} — нажмите для смены модели или настройки`;
    } else if (c.kind === "offline" || c.kind === "connection") {
      pill.classList.add("is-warn");
      txt.textContent = pref && fullModel ? displayModel : "Не подключено";
      pill.title = `${c.message || "Сервер ИИ не отвечает"} — нажмите для смены модели`;
    } else {
      pill.classList.add("is-warn");
      txt.textContent = fullModel ? displayModel : (pref ? `${pref}: выбрать модель` : "Выбрать модель");
      pill.title = fullModel
        ? `${pdef.title}: ${fullModel} · ${rateHint}`
        : "Нажмите, чтобы быстро выбрать провайдера и модель";
    }
  }

  let costSeq = 0;
  let costTimer = 0;

  function refreshCostEstimate() {
    clearTimeout(costTimer);
    costTimer = setTimeout(runCostEstimate, 120);
  }

  async function runCostEstimate() {
    const box = $("run-cost-box");
    if (!box) return;
    if (!api() || state.running || !state.queue.length) {
      box.classList.add("hidden");
      return;
    }
    const seq = ++costSeq;
    let res = null;
    try {
      res = await api().get_cost_estimate(currentRunOptions());
    } catch (_e) {
      res = null;
    }
    if (seq !== costSeq) return;
    if (!res || !res.ok) {
      box.classList.add("hidden");
      return;
    }
    $("run-cost-text").textContent = res.text || "";
    const warn = $("run-cost-warn");
    warn.textContent = res.warning || "";
    warn.classList.toggle("hidden", !res.warning);
    box.classList.remove("hidden");
  }

  const KEY_HELP = {
    openrouter: {
      steps: [
        "Откройте страницу ключей OpenRouter и войдите в аккаунт.",
        "Нажмите «Create Key», задайте имя и скопируйте ключ (он начинается с sk-or-).",
        "Вставьте ключ в поле выше и нажмите «Проверить подключение».",
      ],
      link: "https://openrouter.ai/keys",
      linkLabel: "Открыть openrouter.ai/keys",
    },
    google: {
      steps: [
        "Откройте Google AI Studio и войдите в свой аккаунт Google.",
        "Нажмите «Create API key» и выберите проект.",
        "Скопируйте ключ (он начинается с AIza) и вставьте его в поле выше.",
      ],
      link: "https://aistudio.google.com/apikey",
      linkLabel: "Открыть Google AI Studio",
    },
    local: {
      steps: [
        "Установите LM Studio, Ollama или Atomic Chat на этот ПК.",
        "Запустите сервер и загрузите модель.",
        "Ключ обычно не нужен — нажмите «Проверить подключение».",
      ],
      link: "",
      linkLabel: "",
    },
    custom: {
      steps: [
        "Получите ключ в кабинете вашего OpenAI-совместимого сервиса.",
        "Укажите адрес сервера в «Расширенные → Адрес сервера».",
        "Вставьте ключ в поле выше и проверьте подключение.",
      ],
      link: "",
      linkLabel: "",
    },
  };

  function toggleKeyHelp(forceOpen = null) {
    const pop = $("key-help-pop");
    const btn = $("btn-key-help");
    if (!pop || !btn) return;
    const next = forceOpen !== null ? Boolean(forceOpen) : pop.classList.contains("hidden");
    if (next) {
      const pid = String(state.editingProvider || "local").toLowerCase();
      const help = KEY_HELP[pid] || KEY_HELP.custom;
      pop.innerHTML = `
        <div class="key-help-title">Как получить ключ</div>
        <ol class="key-help-steps">${help.steps.map((s) => `<li>${escapeHtml(s)}</li>`).join("")}</ol>
        ${help.link ? `<button class="btn btn-secondary btn-xs key-help-link" type="button">${escapeHtml(help.linkLabel)}</button>` : ""}`;
      const linkBtn = pop.querySelector(".key-help-link");
      if (linkBtn) {
        linkBtn.addEventListener("click", () => {
          if (api()) api().open_external_url(help.link);
        });
      }
    }
    pop.classList.toggle("hidden", !next);
    btn.setAttribute("aria-expanded", String(next));
  }

  async function copyPlainText(txt) {
    try {
      await navigator.clipboard.writeText(txt);
      showToast("Скопировано в буфер обмена", "ok");
    } catch (_) {
      const ta = document.createElement("textarea");
      ta.value = txt;
      document.body.appendChild(ta);
      ta.select();
      try {
        document.execCommand("copy");
        showToast("Скопировано в буфер обмена", "ok");
      } catch (__) {
        showToast("Не удалось скопировать", "warn");
      } finally {
        ta.remove();
      }
    }
  }

  function buildModelRowsHtml(list, pdef, selectedId, attrName) {
    return list.map((m) => {
      const selected = Boolean(selectedId) && m.id === selectedId;
      const price = formatCompactPriceTag(m, pdef.is_local);
      const subParts = [];
      if (m.name && m.name !== m.id) subParts.push(m.name);
      if (m.context_length) subParts.push(`${formatTokensCompact(m.context_length)} контекст`);
      const role = m.rec_label ? `<span class="qm-role">${escapeHtml(m.rec_label)}</span>` : "";
      return `<button class="qm-item ${selected ? "is-selected" : ""} ${m.rec_key ? "is-recommended" : ""}" type="button" role="option" aria-selected="${String(selected)}" ${attrName}="${escapeHtml(m.id)}">
        <span class="qm-item-main">
          <span class="qm-item-id" title="${escapeHtml(m.id)}">${escapeHtml(m.id)}</span>
          ${role || subParts.length ? `<span class="qm-item-sub">${role}${escapeHtml(subParts.join(" · "))}</span>` : ""}
        </span>
        ${price.text ? `<span class="qm-price ${price.free ? "is-free" : ""}">${escapeHtml(price.text)}</span>` : ""}
      </button>`;
    }).join("");
  }

  function buildModelListHtml(list, pdef, selectedId, attrName, query, cap) {
    const items = Array.isArray(list) ? list : [];
    if (query) {
      return buildModelRowsHtml(items.slice(0, cap), pdef, selectedId, attrName);
    }
    const rec = items.filter((m) => m.rec_key).sort((a, b) => Number(a.rec_order || 0) - Number(b.rec_order || 0));
    const rest = items.filter((m) => !m.rec_key);
    if (!rec.length) {
      return buildModelRowsHtml(rest.slice(0, cap), pdef, selectedId, attrName);
    }
    return `<div class="qm-section-head">Рекомендуемые</div>`
      + buildModelRowsHtml(rec, pdef, selectedId, attrName)
      + `<div class="qm-section-divider" role="separator"></div>`
      + `<div class="qm-section-head">Все модели</div>`
      + buildModelRowsHtml(rest.slice(0, cap), pdef, selectedId, attrName);
  }

  function renderModelSwitcher() {
    const pop = $("model-switcher-popover");
    const tabsEl = $("quick-provider-tabs");
    const listEl = $("quick-model-list");
    const searchEl = $("quick-model-search");
    if (!pop || !tabsEl || !listEl) return;

    const defs = getProviderDefs();
    const curQ = String(state.quickProvider || state.settings.active_provider || "local").toLowerCase();
    tabsEl.innerHTML = defs.map((p) => {
      const slot = getProviderSlot(p.id);
      const ready = p.is_local ? (slot.models_cache || []).length > 0 : Boolean(slot.api_key);
      const shortLbl = p.id === "google" ? "Google" : (p.id === "custom" ? "Свой" : p.label);
      return `<button class="qm-prov-btn ${p.id === curQ ? "is-active" : ""} ${ready ? "has-creds" : ""}" type="button" data-qm-provider="${escapeHtml(p.id)}" title="${escapeHtml(p.title)}">
        <span class="qm-prov-dot" aria-hidden="true"></span>
        <span>${escapeHtml(shortLbl)}</span>
      </button>`;
    }).join("");

    if (searchEl && document.activeElement !== searchEl) {
      searchEl.value = state.quickModelQuery || "";
    }

    const pdef = getProviderDef(curQ);
    const slot = getProviderSlot(curQ);
    const activePid = String((state.settings && state.settings.active_provider) || "local").toLowerCase();
    const activeModel = activePid === curQ ? (state.settings.model || slot.model || "") : (slot.model || "");
    const rawModels = Array.isArray(slot.models_cache) ? slot.models_cache : [];
    const query = String(state.quickModelQuery || "").trim().toLowerCase();
    const filtered = query
      ? rawModels.filter((m) => (`${m.id || ""} ${m.name || ""}`).toLowerCase().includes(query))
      : rawModels;

    if (!filtered.length) {
      let emptyMsg = "Список моделей пока пуст. Нажмите «Обновить» выше.";
      if (!rawModels.length && pdef.requires_key && !slot.api_key) {
        emptyMsg = `Сначала добавьте API-ключ для «${pdef.title}» в настройках.`;
      } else if (rawModels.length && query) {
        emptyMsg = "По запросу ничего не найдено.";
      }
      listEl.innerHTML = `<div class="qm-empty">${escapeHtml(emptyMsg)}</div>`;
      return;
    }

    listEl.innerHTML = buildModelListHtml(
      filtered,
      pdef,
      activePid === curQ ? activeModel : "",
      "data-qm-model",
      query,
      100
    );
  }

  function toggleModelSwitcher(forceOpen = null) {
    const pop = $("model-switcher-popover");
    const pill = $("header-ai-pill");
    if (!pop || !pill) return;
    const next = forceOpen !== null ? Boolean(forceOpen) : !state.quickSwitcherOpen;
    state.quickSwitcherOpen = next;
    pop.classList.toggle("hidden", !next);
    pill.setAttribute("aria-expanded", String(next));
    if (next) {
      state.quickProvider = String((state.settings && state.settings.active_provider) || "local").toLowerCase();
      renderModelSwitcher();
      if ($("quick-model-search")) {
        setTimeout(() => $("quick-model-search") && $("quick-model-search").focus(), 20);
      }
    }
  }

  // Рендер очереди (обложка или инициалы + короткие человеческие статусы)
  function renderQueue() {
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

    if (!count) {
      list.innerHTML = '<div class="queue-empty">Добавьте книгу через центр окна или кнопки выше.</div>';
      return;
    }

    list.innerHTML = state.queue.map((it) => {
      const sel = it.id === state.activeId ? "is-selected" : "";
      const stCls = it.status === "running" ? "is-running"
        : it.status === "done" ? "is-done"
        : it.status === "error" ? "is-error"
        : (it.status === "stopped" || it.has_checkpoint) ? "is-stopped" : "";
      const statusIcon = it.status === "done"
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
      const authorPart = it.book_author ? `${it.book_author} · ` : `${String(it.ext || "").toUpperCase()} · `;
      const subLine = `${authorPart}${sizeStr || it.encoding || "UTF-8"}`;
      const ckptDone = Number(it.checkpoint_completed || 0);
      const ckptTotal = Number(it.checkpoint_total || 0);
      const ckptText = ckptTotal > 0
        ? `Найден сохранённый прогресс (${ckptDone} из ${ckptTotal} порций)`
        : `Найден сохранённый прогресс (${Math.round(pct)}%)`;
      const checkpointHtml = it.has_checkpoint && it.status !== "running" ? `
            <div class="q-ckpt-block">
              <span>${escapeHtml(ckptText)}</span>
              <span class="q-ckpt-actions">
                <button class="q-ckpt-btn is-primary" type="button" data-ckpt-resume="${escapeHtml(it.id)}">Продолжить</button>
                <button class="q-ckpt-btn" type="button" data-ckpt-restart="${escapeHtml(it.id)}">Начать заново</button>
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
            ${checkpointHtml}
          </div>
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

  function clearPreview(isLoading = false) {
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
  const KIND_LABELS = {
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

  function updateEditFilterCounts(cards) {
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

  function updateSearchUI() {
    const val = ($("edit-search").value || "").length > 0;
    $("edit-search-kbd").classList.toggle("hidden", val);
    $("btn-clear-search").classList.toggle("hidden", !val);
  }

  async function handleEditDecision(editId, decision) {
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
      refreshLibraryQuiet();
      showToast(decision === "rejected" ? "Правка отклонена" : "Правка принята", "ok");
    } else if (res && res.message) {
      showToast(res.message, "warn");
    }
  }

  async function handleBulkDecision(editIds, decision, label = "") {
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
      refreshLibraryQuiet();
      const word = decision === "rejected" ? "Отклонено" : "Принято";
      showToast(`${word}${label ? ` (${label})` : ""}: ${res.updated || editIds.length}`, "ok");
    } else if (res && res.message) {
      showToast(res.message, "warn");
    }
  }

  async function handleFastBatch(ids) {
    if (!api() || !state.activeId || state.running || !ids.length) return;
    const itemId = state.activeId;
    const res = await api().accept_edits_batch(itemId, ids, "accepted");
    if (!res || !res.ok) return;
    const prev = res.prev_decisions || {};
    requestAnimationFrame(() => {
      applyLocalDecisions(Object.keys(prev), "accepted");
      state.bookCompareDirty = true;
      renderEditsFeed();
    });
    refreshLibraryQuiet();
    showToast(`Принято: ${Object.keys(prev).length}`, "ok", {
      label: "Отменить",
      onClick: async () => {
        const r = await api().restore_decisions_batch(itemId, prev);
        if (r && r.ok) {
          for (const c of (state.activePreview && state.activePreview.edits) || []) {
            if (prev[c.id]) c.decision = prev[c.id];
          }
          renderEditsFeed();
        }
      },
    });
  }

  async function handleAcceptConfident() {
    if (!api() || !state.activeId || state.running) return;
    const feed = $("edits-feed");
    const prevScroll = feed ? feed.scrollTop : 0;
    const res = await api().accept_confident_edits(state.activeId);
    if (res && res.ok) {
      if (res.preview && res.preview.ok) {
        applyPreviewPayload(res.preview);
        if (feed) feed.scrollTop = prevScroll;
      }
      refreshLibraryQuiet();
      showToast(res.updated ? `Принято уверенных правок: ${res.updated}` : "Все уверенные правки уже приняты", "ok");
    }
  }

  // ---- Принять всё + Undo -------------------------------------------------
  function ruPlural(n, one, few, many) {
    const m10 = n % 10, m100 = n % 100;
    if (m10 === 1 && m100 !== 11) return one;
    if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return few;
    return many;
  }

  function updateAcceptAllButton(list) {
    const btn = $("btn-accept-all");
    if (!btn) return;
    const n = (list || []).filter((c) => c.decision !== "accepted" && c.revertible !== false).length;
    btn.textContent = n > 0 ? `Принять всё (${n})` : "Всё принято";
    btn.disabled = n === 0;
  }

  function applyLocalDecisions(ids, decision) {
    const pv = state.activePreview;
    if (!pv || !pv.edits) return;
    const set = new Set(ids);
    for (const c of pv.edits) {
      if (set.has(c.id)) c.decision = decision;
    }
  }

  async function handleAcceptAll() {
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
      renderEditsFeed();
    });
    refreshLibraryQuiet();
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
          renderEditsFeed();
        }
      },
    });
  }

  // ---- OTA ----------------------------------------------------------------
  const updateUi = { info: {}, version: "" };

  function mergeUpdateInfo(src) {
    if (!src) return;
    Object.assign(updateUi.info, src);
    if (src.current_version) updateUi.version = src.current_version;
    renderUpdateBadge();
    renderSettingsUpdateBlock();
    renderUpdateModal();
  }

  function renderUpdateBadge() {
    const b = $("btn-update-badge");
    if (!b) return;
    const i = updateUi.info;
    const show = Boolean(i.update_available && i.latest_version);
    b.classList.toggle("hidden", !show);
    if (show) b.textContent = `Доступно обновление v${i.latest_version}`;
  }

  function updatePhase(i) {
    if (i.phase) return i.phase;
    if (i.installing) return "installing";
    if (i.downloading) return "downloading";
    if (i.checking) return "checking";
    if (i.ready_to_install) return "ready";
    return "idle";
  }

  function updateBusy(i) {
    const phase = updatePhase(i);
    return Boolean(i.downloading || i.installing || phase === "cancelling" || phase === "preparing");
  }

  function renderSettingsUpdateBlock() {
    const v = $("settings-app-version");
    const s = $("settings-update-status");
    const i = updateUi.info;
    const phase = updatePhase(i);
    if (v) v.textContent = updateUi.version || "—";
    if (s) {
      s.textContent = phase === "checking" ? "проверяем…"
        : phase === "downloading" ? "загружаем…"
        : phase === "preparing" ? "проверяем обновление…"
        : phase === "installing" ? "устанавливаем…"
        : i.update_available ? `доступна v${i.latest_version}`
        : i.error ? "нет связи с GitHub"
        : i.latest_version ? "у вас последняя версия" : "не проверялось";
    }
  }

  function renderUpdateModal() {
    const i = updateUi.info;
    const ver = $("update-versions");
    if (!ver) return;
    ver.textContent = `v${updateUi.version || "?"} → v${i.latest_version || "?"}`;
    $("update-notes").textContent = i.release_notes || "Список изменений не указан.";
    const phase = updatePhase(i);
    const busy = updateBusy(i);
    const msg = $("update-message");
    if (msg) {
      msg.textContent = i.message || "";
      msg.classList.toggle("is-error", phase === "error" || Boolean(i.error));
    }
    const pct = Math.max(0, Math.min(100, Number(i.progress_pct || 0)));
    const showProgress = busy || phase === "ready" || phase === "error";
    $("update-progress-wrap").classList.toggle("hidden", !showProgress);
    $("update-progress-bar").style.width = `${pct}%`;
    $("update-progress-text").textContent = `${Math.round(pct)}%`;
    const primary = $("btn-update-primary");
    const closeBtn = $("btn-close-update");
    const laterBtn = $("btn-update-later");
    const frozen = Boolean(i.is_frozen !== undefined ? i.is_frozen : updateUi.frozen);
    primary.textContent = !frozen ? "Открыть на GitHub"
      : phase === "downloading" ? "Загрузка…"
      : phase === "cancelling" ? "Отмена…"
      : phase === "preparing" ? "Проверка…"
      : phase === "installing" ? "Установка и перезапуск…"
      : phase === "ready" || i.ready_to_install ? "Обновить и перезапустить"
      : "Скачать и обновить";
    primary.disabled = busy || phase === "checking";
    if (closeBtn) closeBtn.disabled = Boolean(i.downloading || phase === "cancelling");
    if (laterBtn) laterBtn.textContent = i.downloading ? "Отменить загрузку" : "Позже";
  }

  function handleUpdateEvent(ev) {
    mergeUpdateInfo(ev);
    if (ev.type === "update_status" && ev.phase === "cancelled") {
      showToast("Загрузка обновления отменена", "info");
      return;
    }
    if (ev.manual && ev.type === "update_status" && !ev.checking) {
      showToast(ev.update_available ? `Доступна версия v${ev.latest_version}`
        : (ev.error ? (ev.message || "Не удалось проверить обновления") : "Установлена последняя версия"), "info");
    }
  }

  async function handleCheckUpdates() {
    if (!api() || !api().check_for_updates) return;
    updateUi.info.checking = true;
    renderSettingsUpdateBlock();
    const res = await api().check_for_updates(true);
    updateUi.info.checking = false;
    mergeUpdateInfo(res);
  }

  async function handleUpdatePrimaryAction() {
    const i = updateUi.info;
    if (updateBusy(i) || i.checking) return;
    if (!updateUi.frozen) {
      if (api()) api().open_release_page(i.release_url || "");
      return;
    }
    let res = null;
    if (api() && api().download_and_install_update) {
      res = await api().download_and_install_update();
    } else if (i.ready_to_install) {
      res = await api().install_update_and_restart();
    } else {
      res = await api().start_update_download();
    }
    if (res && !res.ok && res.message) showToast(res.message, "warn");
    if (res && res.ok) mergeUpdateInfo(res);
  }

  function initUpdateUi() {
    const open = () => { renderUpdateModal(); $("modal-update").classList.remove("hidden"); };
    const close = () => {
      if (updateUi.info.downloading) return;
      $("modal-update").classList.add("hidden");
    };
    $("btn-update-badge").addEventListener("click", open);
    $("btn-close-update").addEventListener("click", close);
    $("btn-update-later").addEventListener("click", async () => {
      if (updateUi.info.downloading) {
        if (api() && api().cancel_update_download) await api().cancel_update_download();
        return;
      }
      close();
    });
    $("btn-update-primary").addEventListener("click", handleUpdatePrimaryAction);
    $("btn-check-updates").addEventListener("click", handleCheckUpdates);
    setTimeout(async () => {
      try {
        if (api() && api().get_update_state) {
          const st = await api().get_update_state();
          mergeUpdateInfo(st);
          if (api().get_initial_state) {
            const init = await api().get_initial_state();
            updateUi.frozen = Boolean(init && init.is_frozen);
            if (init && init.app_version) { updateUi.version = init.app_version; renderSettingsUpdateBlock(); }
          }
        }
      } catch (_e) { /* офлайн: молча */ }
    }, 1500);
  }

  async function handleGroupDecision(chapter, decision) {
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
      const actionWord = decision === "rejected" ? "Отклонено" : "Принято";
      const extra = res.skipped_non_revertible ? ` (структурных без отката: ${res.skipped_non_revertible})` : "";
      showToast(`${actionWord} в главе: ${res.updated || 0}${extra}`, "ok");
    } else if (res && res.message) {
      showToast(res.message, "warn");
    }
  }

  function renderEditsSkeletons() {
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

  function renderEditCardHtml(c) {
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

  function renderEditsFeed() {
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

  function jumpToTextInBook(needle) {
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

  function updateBookEditableState() {
    const editableVal = state.running ? "false" : "true";
    document.querySelectorAll("#book-compare-grid [data-p-idx], #book-reader-content [data-p-idx]").forEach((node) => {
      node.setAttribute("contenteditable", editableVal);
      node.setAttribute("spellcheck", "false");
    });
  }

  function setBookMode(mode) {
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

  function setBookScope(scope) {
    state.bookScope = scope === "changes" ? "changes" : "all";
    document.querySelectorAll("#book-scope-modes .seg-btn").forEach((b) => {
      b.classList.toggle("is-active", b.dataset.bookScope === state.bookScope);
    });
    $("book-compare-grid").classList.toggle("only-changes", state.bookScope === "changes");
    state.activeChangePos = -1;
  }

  function navigateChange(delta) {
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

  function updateMetaSummaryLine() {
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

  function hydrateXmlTabFromPreview(pv, highlightText = "") {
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
  function applyPreviewPayload(pv, highlightText = "") {
    if (!pv || !pv.ok) return;
    state.activePreview = pv;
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

  function renderDiffLines(lines, added, removed) {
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

  function classifyLogLine(rawLine) {
    const s = String(rawLine || "");
    const m = s.match(/^\s*\[(INFO|WARN|WARNING|ERROR|OK)\]\s*(.*)$/i);
    if (m) {
      const tag = m[1].toUpperCase();
      const lvl = (tag === "WARN" || tag === "WARNING") ? "warning"
        : tag === "ERROR" ? "error" : "info";
      return {
        lvl,
        tag: lvl === "warning" ? "WARN" : lvl === "error" ? "ERROR" : "INFO",
        msg: m[2],
      };
    }
    if (/\bошибк|\berror\b/i.test(s)) return { lvl: "error", tag: "ERROR", msg: s };
    if (/\bпредупр|\bwarning\b/i.test(s)) return { lvl: "warning", tag: "WARN", msg: s };
    return { lvl: "info", tag: "INFO", msg: s };
  }

  function getNormalizedLogEntries() {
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

  function renderLogs() {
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

  let _monoMeasureCanvas = null;
  let _xmlWrapMirror = null;
  function getMonoCharWidth(el) {
    if (!_monoMeasureCanvas) _monoMeasureCanvas = document.createElement("canvas");
    const ctx = _monoMeasureCanvas.getContext("2d");
    const cs = getComputedStyle(el);
    ctx.font = `${cs.fontSize || "12.5px"} ${cs.fontFamily || "monospace"}`;
    return ctx.measureText("M").width || 7.5;
  }

  function syncXmlGutter() {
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

  function syncXmlHighlight() {
    const ed = $("xml-editor");
    const hi = $("xml-highlight");
    hi.innerHTML = highlightXml(ed.value) + "\n";
    hi.scrollTop = ed.scrollTop;
    hi.scrollLeft = ed.scrollLeft;
    syncXmlGutter();
  }

  // Переключение вкладок и XML-режимов
  function switchTab(tabName) {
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

  function setXmlMode(mode) {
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
  function initSplitter() {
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
  function computeEnabledStagesFromUI() {
    const enabled = ["encoding", "save"];
    if ($("chk-structure").checked || $("chk-typography").checked) {
      enabled.push("structure");
    }
    if ($("chk-use-ai").checked) {
      if ($("chk-ai-meta").checked) enabled.push("metadata");
      if ($("chk-ai-headings").checked) enabled.push("headings");
      if ($("chk-ai-ocr").checked) enabled.push("ocr");
      if ($("chk-ai-proofread").checked) enabled.push("proofread");
    }
    return enabled;
  }

  function syncProcStepperList() {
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

  function resetStepper(enabledList) {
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

  function syncIdleStepper() {
    if (!state.running) {
      resetStepper(computeEnabledStagesFromUI());
    }
  }

  function setStageState(stageId, st) {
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

  function updateCounters(t) {
    state.lastTotals = t || {};
  }

  function setRunningUI(isRunning) {
    state.running = isRunning;
    if (isRunning && $("run-cost-box")) $("run-cost-box").classList.add("hidden");
    if (!isRunning) refreshCostEstimate();
    $("btn-run").disabled = isRunning;
    $("btn-run").classList.toggle("is-busy", isRunning);
    $("btn-stop").disabled = !isRunning;
    $("btn-clear-queue").disabled = isRunning || state.queue.length === 0;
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
  function setPollRate(ms) {
    if (state.pollTimer) clearInterval(state.pollTimer);
    state.pollTimer = setInterval(pollEvents, ms);
  }

  let pollingInFlight = false;
  async function pollEvents() {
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

  function setSettingsTab(tabId) {
    const valid = ["providers", "proofread", "dictionary", "library", "advanced"];
    const clean = valid.includes(tabId) ? tabId : "providers";
    state.settingsTab = clean;
    toggleSettingsModelDropdown(false);
    if ($("settings-tabs")) {
      $("settings-tabs").querySelectorAll("[data-settings-tab]").forEach((btn) => {
        const active = btn.dataset.settingsTab === clean;
        btn.classList.toggle("is-active", active);
        btn.setAttribute("aria-selected", String(active));
      });
    }
    valid.forEach((id) => {
      const panel = $(`settings-panel-${id}`);
      if (panel) panel.classList.toggle("hidden", id !== clean);
    });
  }

  function flushCurrentProviderDraft() {
    const pid = String(state.editingProvider || "local").toLowerCase();
    const base = getProviderSlot(pid);
    state.draftProviders[pid] = {
      ...base,
      ...(state.draftProviders[pid] || {}),
      base_url: $("set-url") ? $("set-url").value.trim() : base.base_url,
      api_key: $("set-key") ? $("set-key").value.trim() : base.api_key,
      model: $("set-model") && $("set-model").value ? $("set-model").value : (base.model || ""),
    };
  }

  function getEditingProviderDraft(pid) {
    const clean = String(pid || state.editingProvider || "local").toLowerCase();
    return {
      ...getProviderSlot(clean),
      ...(state.draftProviders[clean] || {}),
    };
  }

  function renderProviderSelector() {
    const host = $("provider-selector");
    if (!host) return;
    const defs = getProviderDefs();
    const activePid = String(state.editingProvider || "local").toLowerCase();
    host.innerHTML = defs.map((p) => {
      const d = getEditingProviderDraft(p.id);
      const isAct = p.id === activePid;
      let badge = "Не настроен";
      let ready = false;
      if (p.is_local) {
        badge = (d.models_cache || []).length ? `Моделей: ${d.models_cache.length}` : "Локально";
        ready = (d.models_cache || []).length > 0;
      } else if (d.api_key) {
        badge = (d.models_cache || []).length ? `Готов · ${d.models_cache.length}` : "Ключ задан";
        ready = true;
      } else if (!p.requires_key && d.base_url) {
        badge = "OpenAI API";
      }
      return `
        <button class="provider-card ${isAct ? "is-active" : ""}" type="button" role="radio" aria-checked="${String(isAct)}" data-provider-id="${escapeHtml(p.id)}">
          <div class="provider-card-top">
            <span class="provider-card-title">${escapeHtml(p.label)}</span>
            <span class="provider-card-badge ${ready ? "is-ready" : ""}">${escapeHtml(badge)}</span>
          </div>
          <span class="provider-card-desc" title="${escapeHtml(p.description || "")}">${escapeHtml(p.description || "")}</span>
        </button>
      `;
    }).join("");
  }

  function renderSettingsModelPrice() {
    const bar = $("set-model-price");
    const sel = $("set-model");
    const pid = String(state.editingProvider || "local").toLowerCase();
    const mid = sel ? (sel.value || "") : "";
    const pdef = getProviderDef(pid);
    const d = getEditingProviderDraft(pid);
    const trigName = $("set-model-trigger-name");
    const trigRate = $("set-model-trigger-rate");
    if (trigName) {
      trigName.textContent = mid || "— выберите или загрузите модель —";
      trigName.title = mid;
    }
    if (trigRate) {
      const metaItem = (Array.isArray(d.models_cache) ? d.models_cache : []).find((m) => m.id === mid) || { id: mid };
      const prTag = mid ? formatCompactPriceTag(metaItem, pdef.is_local) : { text: "", free: false };
      trigRate.textContent = prTag.text || "";
      trigRate.classList.toggle("hidden", !prTag.text);
    }
    if (!bar) return;
    if (!mid) {
      bar.textContent = "Выберите или загрузите модель, чтобы увидеть тариф за 1M токенов.";
      return;
    }
    const pricing = resolveClientPricing(pid, mid);
    bar.textContent = formatPriceRateRu(pricing);
  }

  function positionSettingsModelDropdown() {
    const trig = $("set-model-trigger");
    const dd = $("set-model-dropdown");
    if (!trig || !dd || dd.classList.contains("hidden")) return;
    const rect = trig.getBoundingClientRect();
    const spaceBelow = window.innerHeight - rect.bottom - 14;
    const ddH = Math.min(260, dd.scrollHeight || 240);
    const openUp = spaceBelow < 170 && rect.top > spaceBelow;
    dd.style.width = `${Math.max(240, rect.width)}px`;
    dd.style.left = `${Math.max(8, Math.min(rect.left, window.innerWidth - rect.width - 8))}px`;
    if (openUp) {
      dd.style.top = `${Math.max(8, rect.top - ddH - 4)}px`;
    } else {
      dd.style.top = `${Math.min(window.innerHeight - ddH - 8, rect.bottom + 4)}px`;
    }
  }

  function toggleSettingsModelDropdown(forceOpen = null) {
    const trig = $("set-model-trigger");
    const dd = $("set-model-dropdown");
    if (!trig || !dd) return;
    const next = forceOpen !== null ? Boolean(forceOpen) : !state.settingsModelDropdownOpen;
    state.settingsModelDropdownOpen = next;
    dd.classList.toggle("hidden", !next);
    trig.setAttribute("aria-expanded", String(next));
    if (next) {
      renderSettingsModelOptions();
      positionSettingsModelDropdown();
      if ($("set-model-search")) {
        setTimeout(() => $("set-model-search") && $("set-model-search").focus(), 20);
      }
    }
  }

  function selectSettingsModel(modelId) {
    const sel = $("set-model");
    if (sel) sel.value = modelId || "";
    const pid = String(state.editingProvider || "local").toLowerCase();
    state.draftProviders[pid] = {
      ...getProviderSlot(pid),
      ...(state.draftProviders[pid] || {}),
      model: modelId || "",
    };
    renderSettingsModelPrice();
    renderSettingsModelOptions();
    toggleSettingsModelDropdown(false);
  }

  function renderSettingsModelOptions() {
    const sel = $("set-model");
    const listEl = $("set-model-list");
    const pid = String(state.editingProvider || "local").toLowerCase();
    const d = getEditingProviderDraft(pid);
    const cache = Array.isArray(d.models_cache) ? d.models_cache : [];
    const query = String(state.settingsModelQuery || "").trim().toLowerCase();
    let list = cache.slice();
    if (query) {
      list = list.filter((m) => (`${m.id || ""} ${m.name || ""}`).toLowerCase().includes(query));
    }
    const selectedId = d.model || "";
    if (selectedId && !query && !list.some((m) => m.id === selectedId)) {
      list.unshift({ id: selectedId, name: selectedId });
    }
    const effSel = (selectedId && list.some((m) => m.id === selectedId))
      ? selectedId
      : (list[0] ? list[0].id : (selectedId || ""));
    if (sel) sel.value = effSel;

    if (listEl) {
      if (!list.length) {
        const msg = query ? "По запросу модели не найдены." : "Список пуст — нажмите кнопку обновления справа.";
        listEl.innerHTML = `<div class="qm-empty">${escapeHtml(msg)}</div>`;
      } else {
        const pdef = getProviderDef(pid);
        listEl.innerHTML = buildModelListHtml(list, pdef, effSel, "data-set-model", query, 300);
      }
    }
    renderSettingsModelPrice();
    if (state.settingsModelDropdownOpen) positionSettingsModelDropdown();
  }

  function syncCustomDictHiddenField() {
    if ($("set-custom-dict")) {
      $("set-custom-dict").value = (state.settingsCustomDictTerms || []).join(", ");
    }
  }

  function renderCustomDictTags() {
    const box = $("set-custom-dict-tags");
    const clrBtn = $("btn-dict-custom-clear");
    const terms = Array.isArray(state.settingsCustomDictTerms) ? state.settingsCustomDictTerms : [];
    syncCustomDictHiddenField();
    if (clrBtn) clrBtn.classList.toggle("hidden", terms.length === 0);
    if (!box) return;
    if (!terms.length) {
      box.innerHTML = '<span class="field-hint">Пока не добавлено ни одного слова.</span>';
      return;
    }
    box.innerHTML = terms.map((w, idx) => `
      <span class="dict-tag">
        <span>${escapeHtml(w)}</span>
        <button class="dict-tag-rm" type="button" data-dict-rm="${idx}" aria-label="Удалить слово ${escapeHtml(w)}" title="Удалить">×</button>
      </span>
    `).join("");
  }

  function addCustomDictTerms(rawStr) {
    const pieces = String(rawStr || "").split(/[,;\n\r]+/).map((s) => s.trim()).filter(Boolean);
    if (!pieces.length) return;
    const cur = Array.isArray(state.settingsCustomDictTerms) ? state.settingsCustomDictTerms.slice() : [];
    const seen = new Set(cur.map((x) => x.toLowerCase()));
    let added = 0;
    for (const p of pieces) {
      if (!seen.has(p.toLowerCase())) {
        seen.add(p.toLowerCase());
        cur.push(p);
        added += 1;
      }
    }
    state.settingsCustomDictTerms = cur;
    renderCustomDictTags();
    if ($("set-dict-add-input")) $("set-dict-add-input").value = "";
    if (!added && pieces.length) showToast("Слово уже есть в словаре", "info");
  }

  function renderAutoDictPills() {
    const autoBox = $("set-dict-auto");
    const cntEl = $("set-dict-auto-count");
    const resetBtn = $("btn-dict-auto-reset");
    const rawNames = Array.isArray(state.settingsDictAutoNames) ? state.settingsDictAutoNames : [];
    const dedup = [];
    const seen = new Set();
    for (const n of rawNames) {
      const clean = String(n || "").trim();
      const key = clean.toLowerCase();
      if (clean && !seen.has(key)) {
        seen.add(key);
        dedup.push(clean);
      }
    }
    const q = String(state.settingsDictAutoQuery || "").trim().toLowerCase();
    const filtered = q ? dedup.filter((n) => n.toLowerCase().includes(q)) : dedup;
    if (cntEl) cntEl.textContent = q ? `${filtered.length}/${dedup.length}` : String(dedup.length);
    if (resetBtn) resetBtn.classList.toggle("hidden", !q);
    if (!autoBox) return;
    if (!dedup.length) {
      autoBox.innerHTML = '<span class="field-hint">Имена из открытой книги определяются автоматически после загрузки.</span>';
      return;
    }
    if (!filtered.length) {
      autoBox.innerHTML = '<span class="field-hint">По запросу совпадений нет.</span>';
      return;
    }
    autoBox.innerHTML = filtered
      .map((n) => `<span class="dict-pill" title="Защищено автоматически по тексту книги">${escapeHtml(n)}</span>`)
      .join("");
  }

  function selectSettingsProvider(pid, flushPrev = true) {
    if (flushPrev && $("set-url") && $("set-key")) {
      flushCurrentProviderDraft();
    }
    const clean = String(pid || "local").toLowerCase();
    state.editingProvider = clean;
    toggleSettingsModelDropdown(false);
    const pdef = getProviderDef(clean);
    const d = getEditingProviderDraft(clean);

    renderProviderSelector();
    if ($("settings-local-presets-wrap")) {
      $("settings-local-presets-wrap").classList.toggle("hidden", clean !== "local");
    }
    if ($("set-url")) {
      $("set-url").value = d.base_url || pdef.default_url || "";
      $("set-url").placeholder = pdef.default_url || "";
    }
    if ($("set-key")) {
      $("set-key").value = d.api_key || "";
      $("set-key").placeholder = pdef.key_placeholder || "Вставьте ключ API";
      $("set-key").type = state.keyVisible ? "text" : "password";
    }
    if ($("set-key-hint")) {
      $("set-key-hint").textContent = pdef.key_hint || "Ключ сохраняется отдельно для каждого провайдера.";
    }
    state.settingsModelQuery = "";
    if ($("set-model-search")) $("set-model-search").value = "";
    renderSettingsModelOptions();

    const normUrl = (u) => String(u || "").replace(/\/+$/, "").toLowerCase();
    const presetsEl = $("settings-presets");
    if (presetsEl) {
      presetsEl.innerHTML = state.presets.map((p) => {
        const isAct = normUrl(p.url) === normUrl($("set-url").value);
        return `<button class="filter-pill ${isAct ? "is-active" : ""}" data-url="${escapeHtml(p.url)}" title="${escapeHtml(p.url)}" type="button">${escapeHtml(p.label)}</button>`;
      }).join("");
      presetsEl.querySelectorAll("button").forEach((btn) => {
        btn.addEventListener("click", () => {
          $("set-url").value = btn.dataset.url;
          presetsEl.querySelectorAll("button").forEach((b) => b.classList.toggle("is-active", b === btn));
          testSettingsConnection();
        });
      });
    }

    const activePid = String((state.settings && state.settings.active_provider) || "local").toLowerCase();
    if (clean === activePid) {
      renderModalConnStatus(state.connection);
    } else if (d.requires_key && !d.api_key) {
      renderModalConnStatus({ connected: false, kind: "idle", message: "Вставьте API-ключ и проверьте подключение" });
    } else {
      renderModalConnStatus({ connected: false, kind: "idle", message: "Нажмите «Проверить подключение»" });
    }
  }

  // Модалка настроек (фиксированный двухколоночный макет, 5 разделов)
  function populateSettingsModal() {
    const s = state.settings;
    state.draftProviders = {};
    const activePid = String(s.active_provider || "local").toLowerCase();
    state.editingProvider = activePid;
    $("btn-toggle-key").textContent = state.keyVisible ? "Скрыть" : "Показать";
    $("set-timeout").value = String(s.timeout || 120);
    $("set-batch").value = String(s.batch_size || 25);
    $("set-concurrency").value = String(s.ai_concurrency || 1);
    $("set-autoconnect").checked = Boolean(s.auto_connect !== false);
    $("set-fast-nothink").checked = Boolean(s.fast_no_think !== false);
    $("set-verify-review").checked = Boolean(s.verify_review_edits !== false);
    if ($("set-ai-arbiter")) $("set-ai-arbiter").checked = s.ai_arbiter_enabled !== false;
    if ($("set-check-updates")) $("set-check-updates").checked = s.check_updates_on_start !== false;
    renderSettingsUpdateBlock();
    if ($("set-library-dir")) $("set-library-dir").value = s.library_dir || "";
    if ($("set-backup-source")) $("set-backup-source").checked = Boolean(s.backup_source !== false);
    setSaveMode(state.saveMode || s.save_mode || "library", false);

    selectSettingsProvider(activePid, false);

    const terms = Array.isArray(s.custom_dictionary) ? s.custom_dictionary : [];
    state.settingsCustomDictTerms = terms.map((x) => String(x || "").trim()).filter(Boolean);
    state.settingsDictAutoQuery = "";
    if ($("set-dict-auto-search")) $("set-dict-auto-search").value = "";
    renderCustomDictTags();
    renderAutoDictPills();
  }

  async function refreshSettingsDictionary() {
    if (!api() || !api().get_book_dictionary) return;
    try {
      const res = await api().get_book_dictionary(state.activeId || "");
      if (!res || !res.ok) return;
      state.settingsDictAutoNames = Array.isArray(res.auto_names) ? res.auto_names : [];
      renderAutoDictPills();
      if (Array.isArray(res.custom_terms)) {
        state.settingsCustomDictTerms = res.custom_terms.map((x) => String(x || "").trim()).filter(Boolean);
        renderCustomDictTags();
      }
    } catch (_e) {
      // Игнорируем ошибку загрузки словаря в автономном окружении
    }
  }

  function renderModalConnStatus(c) {
    const box = $("settings-conn-status");
    const txt = $("settings-conn-text");
    if (!box || !txt) return;
    box.className = "conn-inline-status";
    if (!c) return;
    const latStr = c.latency_ms != null ? ` (${c.latency_ms} мс)` : "";
    box.title = (c.message || "") + latStr;
    if (c.connected) {
      box.classList.add("is-ok");
      txt.textContent = "Подключено";
    } else if (c.kind === "auth") {
      box.classList.add("is-err");
      txt.textContent = "Неверный API-ключ";
    } else if (c.kind === "empty" || c.kind === "connection" || c.kind === "offline") {
      box.classList.add("is-warn");
      txt.textContent = "Не подключено";
    } else {
      txt.textContent = c.message || "Нажмите «Проверить подключение»";
    }
  }

  function openSettingsModal(tabId = "providers") {
    toggleModelSwitcher(false);
    toggleSettingsModelDropdown(false);
    populateSettingsModal();
    setSettingsTab(typeof tabId === "string" ? tabId : "providers");
    $("modal-settings").classList.remove("hidden");
    refreshSettingsDictionary();
  }

  function closeSettingsModal() {
    toggleSettingsModelDropdown(false);
    $("modal-settings").classList.add("hidden");
  }

  function setGuideTab(tabId) {
    const clean = (tabId === "models" || tabId === "settings" || tabId === "resume") ? tabId : "modes";
    document.querySelectorAll("#guide-tabs [data-guide-tab]").forEach((btn) => {
      const active = btn.dataset.guideTab === clean;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", String(active));
    });
    ["modes", "models", "settings", "resume"].forEach((id) => {
      const panel = $(`guide-panel-${id}`);
      if (panel) panel.classList.toggle("hidden", id !== clean);
    });
  }

  function openGuideModal(tab = "modes") {
    toggleModelSwitcher(false);
    setGuideTab(tab);
    $("modal-guide").classList.remove("hidden");
  }

  function closeGuideModal() {
    $("modal-guide").classList.add("hidden");
  }

  function formatDurationHuman(secVal) {
    const sNum = Number(secVal || 0);
    if (!Number.isFinite(sNum) || sNum <= 0) return "—";
    if (sNum < 10) return `${sNum.toFixed(1)} с`;
    const total = Math.round(sNum);
    if (total < 60) return `${total} с`;
    const mins = Math.floor(total / 60);
    const secs = total % 60;
    if (mins < 60) return secs ? `${mins} мин ${secs} с` : `${mins} мин`;
    const hrs = Math.floor(mins / 60);
    const remM = mins % 60;
    return remM ? `${hrs} ч ${remM} мин` : `${hrs} ч`;
  }

  function formatSaveModeRu(mode) {
    if (mode === "library") return "Библиотека книг";
    if (mode === "overwrite") return "Перезаписать (.bak)";
    if (mode === "sidecar") return "Рядом (_fixed.fb2)";
    return mode || "—";
  }

  function formatProofreadModeRu(mode, usedAi) {
    if (!usedAi) return "Базовая очистка (без ИИ)";
    if (mode === "full") return "Полная (все абзацы + двойная проверка)";
    if (mode === "smart") return "Умная (предфильтр)";
    return "Только структура / метаданные с ИИ";
  }

  function buildBookStatsFromLibraryEntry(e) {
    if (!e) return null;
    const usedAi = Boolean(e.used_ai);
    const pid = String(e.provider_id || (usedAi ? (e.ai_usage && e.ai_usage.provider_id) || "" : "")).toLowerCase();
    let provLabel = e.provider_label || "";
    if (!provLabel) {
      if (!usedAi) provLabel = "Без ИИ (базовая очистка)";
      else if (pid) provLabel = getProviderDef(pid).title || pid;
      else provLabel = "ИИ";
    }
    const acc = Number(e.accepted_count || 0);
    const pen = Number(e.pending_review_count || 0);
    const rej = Number(e.rejected_count || 0);
    const totEd = Number(e.edits_total || (acc + pen + rej));
    return {
      book_title: e.title || "Книга",
      book_author: e.author || "",
      status: e.status || "done",
      elapsed_sec: Number(e.elapsed_sec || 0),
      finished_at: Number(e.finished_at || e.updated_at || 0),
      used_ai: usedAi,
      provider_id: pid,
      provider_label: provLabel,
      model: e.model || (e.ai_usage && e.ai_usage.model) || "",
      proofread_mode: e.proofread_mode || "",
      fast_no_think: e.fast_no_think !== false,
      save_mode: e.save_mode || "",
      ai_usage: e.ai_usage || null,
      totals: e.totals || {},
      edits_total: totEd,
      accepted_count: acc,
      pending_count: pen,
      rejected_count: rej,
    };
  }

  function getActiveBookStats() {
    const activeQ = state.queue.find((x) => x.id === state.activeId) || null;
    const pv = (state.activePreview && (!activeQ || state.activePreview.id === activeQ.id))
      ? state.activePreview
      : null;
    let base = (pv && pv.run_stats) || (activeQ && activeQ.run_stats) || null;
    if (!base && state.lastRunResult && (!activeQ || !state.lastRunResult.itemId || state.lastRunResult.itemId === activeQ.id)) {
      const r = state.lastRunResult;
      const pid = String(r.providerId || "").toLowerCase();
      base = {
        book_title: (activeQ && (activeQ.book_title || activeQ.name)) || r.bookName || "Книга",
        book_author: (activeQ && activeQ.book_author) || "",
        status: (activeQ && activeQ.status) || "done",
        elapsed_sec: Number(r.elapsedSec || 0),
        finished_at: 0,
        used_ai: Boolean(r.usedAi),
        provider_id: pid,
        provider_label: r.usedAi ? (pid ? (getProviderDef(pid).title || pid) : "ИИ") : "Без ИИ (базовая очистка)",
        model: r.model || (r.aiUsage && r.aiUsage.model) || "",
        proofread_mode: "",
        fast_no_think: true,
        save_mode: (state.settings && state.settings.save_mode) || "",
        ai_usage: r.aiUsage || null,
        totals: r.totals || {},
        edits_total: Number(r.editsTotal || 0),
        accepted_count: 0,
        pending_count: 0,
        rejected_count: 0,
      };
    }
    if (!base) return null;
    const out = { ...base };
    if (pv && Array.isArray(pv.edits)) {
      const cards = pv.edits;
      out.edits_total = cards.length;
      out.accepted_count = cards.filter((c) => (c.decision || "accepted") === "accepted").length;
      out.pending_count = cards.filter((c) => c.decision === "pending").length;
      out.rejected_count = cards.filter((c) => c.decision === "rejected").length;
    }
    return out;
  }

  function updateStatsButtonVisibility() {
    const hasStats = Boolean(!state.running && getActiveBookStats());
    if ($("btn-book-stats")) $("btn-book-stats").classList.toggle("hidden", !hasStats);
    if ($("menu-book-stats")) $("menu-book-stats").classList.toggle("hidden", !hasStats);
  }

  function renderBookStatsModal(s) {
    if (!s) return;
    const u = s.ai_usage && typeof s.ai_usage === "object" ? s.ai_usage : null;
    const subParts = [s.book_title || "Книга"];
    if (s.book_author) subParts.push(s.book_author);
    if (s.finished_at) subParts.push(formatLibDate(s.finished_at));
    $("bstat-subtitle").textContent = subParts.filter(Boolean).join(" · ");

    const durStr = formatDurationHuman(s.elapsed_sec);
    const hasTokens = Boolean(u && Number(u.total_tokens || 0) > 0);
    const costVal = !s.used_ai
      ? "—"
      : (u && u.is_local)
        ? "$0.00"
        : (u && u.cost_usd != null ? formatCostUsdShort(u.cost_usd, false) : "—");
    const costSub = !s.used_ai
      ? "без ИИ"
      : (u && u.is_local)
        ? "локально"
        : (u && u.estimated ? "оценка" : (u && u.price_source === "api" ? "по тарифу API" : ""));
    const tokVal = hasTokens ? formatTokensCompact(u.total_tokens) : "—";
    const tokSub = hasTokens && Number(u.requests || 0) > 0 ? `${u.requests} запр.` : (s.used_ai ? "0 запр." : "без ИИ");
    const edTotal = Number(s.edits_total || 0);
    const edSub = edTotal > 0
      ? `${s.accepted_count} принт. · ${s.rejected_count} откл.${s.pending_count ? ` · ${s.pending_count} пров.` : ""}`
      : "без правок";

    $("bstat-kpi-grid").innerHTML = [
      ["Время", durStr, s.status === "stopped" ? "на паузе" : "итого"],
      ["Стоимость", costVal, costSub || "расход ИИ"],
      ["Токены", tokVal, tokSub],
      ["Правки", String(edTotal), edSub],
    ].map(([lbl, val, sub]) => `
      <div class="bstat-kpi">
        <span class="bstat-kpi-lbl">${escapeHtml(lbl)}</span>
        <span class="bstat-kpi-val tabular" title="${escapeHtml(val)}">${escapeHtml(val)}</span>
        <span class="bstat-kpi-sub">${escapeHtml(sub)}</span>
      </div>
    `).join("");

    const runRows = [
      ["Провайдер", s.provider_label || "—"],
      ["Модель", s.used_ai ? (s.model || "—") : "Не использовалась"],
      ["Режим", formatProofreadModeRu(s.proofread_mode, s.used_ai)],
    ];
    if (s.used_ai) {
      runRows.push(["Рассуждения", s.fast_no_think ? "Отключены (быстрый режим)" : "Включены"]);
    }
    if (s.save_mode) {
      runRows.push(["Сохранение", formatSaveModeRu(s.save_mode)]);
    }
    $("bstat-run-kv").innerHTML = runRows.map(([k, v]) => `
      <div class="bstat-kv-row">
        <span class="bstat-kv-k">${escapeHtml(k)}</span>
        <span class="bstat-kv-v">${escapeHtml(v)}</span>
      </div>
    `).join("");

    const tokSection = $("bstat-tokens-section");
    if (hasTokens) {
      tokSection.classList.remove("hidden");
      const tRows = [
        ["Вход (prompt)", formatSpacedInt(u.prompt_tokens || 0)],
        ["Кэш (cached)", formatSpacedInt(u.cached_tokens || 0)],
        ["Выход (completion)", formatSpacedInt(u.completion_tokens || 0)],
      ];
      if (Number(u.reasoning_tokens || 0) > 0) {
        tRows.push(["Рассуждения (reasoning)", formatSpacedInt(u.reasoning_tokens)]);
      }
      tRows.push(["Тариф", u.is_local ? "$0.00 (локальный сервер)" : formatPriceRateRu(u)]);
      $("bstat-tokens-kv").innerHTML = tRows.map(([k, v]) => `
        <div class="bstat-kv-row">
          <span class="bstat-kv-k">${escapeHtml(k)}</span>
          <span class="bstat-kv-v tabular">${escapeHtml(v)}</span>
        </div>
      `).join("");
    } else {
      tokSection.classList.add("hidden");
    }

    const t = s.totals || {};
    const catList = [
      ["Типографика", Number(t.typography_fixed || 0)],
      ["Корректура текста", Number(t.text_corrected || 0)],
      ["Всего в абзацах", Number(t.paragraphs_fixed || 0)],
      ["Главы", Number(t.headings_found || 0)],
      ["OCR-склейки", Number(t.ocr_merged || 0)],
      ["Битые ссылки", Number(t.broken_links_removed || 0)],
      ["Метаданные", Number(t.metadata_restored || 0)],
    ].filter(([, val]) => val > 0);
    const edSection = $("bstat-edits-section");
    if (catList.length) {
      edSection.classList.remove("hidden");
      $("bstat-edits-pills").innerHTML = catList.map(([lbl, val]) => `
        <span class="bstat-pill"><span>${escapeHtml(lbl)}</span><strong class="tabular">${val}</strong></span>
      `).join("");
    } else {
      edSection.classList.add("hidden");
    }

    const lines = [
      `Книга: ${s.book_title || "Книга"}${s.book_author ? ` (${s.book_author})` : ""}`,
      `Время: ${durStr}`,
      `Провайдер: ${s.provider_label || "—"}`,
      `Модель: ${s.used_ai ? (s.model || "—") : "без ИИ"}`,
      `Режим: ${formatProofreadModeRu(s.proofread_mode, s.used_ai)}`,
      `Правки: всего ${edTotal} (принято ${s.accepted_count}, на проверке ${s.pending_count}, отклонено ${s.rejected_count})`,
    ];
    if (hasTokens) {
      lines.push(`Токены: ${u.total_tokens} (вход ${u.prompt_tokens || 0}, кэш ${u.cached_tokens || 0}, выход ${u.completion_tokens || 0}, рассуждения ${u.reasoning_tokens || 0}), запросов: ${u.requests || 0}`);
      lines.push(`Стоимость: ${costVal}${costSub ? ` (${costSub})` : ""}`);
    }
    state._openedBookStatsText = lines.join("\n");
  }

  function openBookStatsModal(customStats = null) {
    toggleModelSwitcher(false);
    const target = customStats || getActiveBookStats();
    if (!target) {
      showToast("Статистика появится после обработки книги", "info");
      return;
    }
    state._statsFromLibrary = Boolean(customStats);
    renderBookStatsModal(target);
    $("modal-book-stats").classList.remove("hidden");
  }

  function closeBookStatsModal() {
    $("modal-book-stats").classList.add("hidden");
    state._statsFromLibrary = false;
  }

  async function copyBookStatsReport() {
    const txt = state._openedBookStatsText || "";
    if (!txt) return;
    try {
      await navigator.clipboard.writeText(txt);
      showToast("Отчёт о статистике скопирован", "ok");
    } catch (_) {
      const ta = document.createElement("textarea");
      ta.value = txt;
      document.body.appendChild(ta);
      ta.select();
      try {
        document.execCommand("copy");
        showToast("Отчёт о статистике скопирован", "ok");
      } catch (__) {
        showToast("Не удалось скопировать в буфер", "warn");
      } finally {
        ta.remove();
      }
    }
  }

  async function testSettingsConnection() {
    if (!api()) return;
    flushCurrentProviderDraft();
    const pid = String(state.editingProvider || "local").toLowerCase();
    const btn = $("btn-test-conn");
    const refBtn = $("btn-refresh-models");
    if (btn) btn.disabled = true;
    if (refBtn) {
      refBtn.disabled = true;
      refBtn.classList.add("is-spin");
    }
    if ($("settings-conn-status")) $("settings-conn-status").className = "conn-inline-status";
    if ($("settings-conn-text")) $("settings-conn-text").textContent = "Проверка и загрузка моделей…";

    const res = await api().test_connection(
      $("set-url").value.trim(),
      $("set-key").value.trim(),
      Number($("set-timeout").value || 120),
      pid
    );
    if (btn) btn.disabled = false;
    if (refBtn) {
      refBtn.disabled = false;
      refBtn.classList.remove("is-spin");
    }

    state.connection = res;
    if (res.ok) {
      state.models = res.models || [];
      if (Array.isArray(res.models_meta)) state.modelsMeta = res.models_meta;
      if (res.active_pricing) state.activePricing = res.active_pricing;
      if (res.settings) state.settings = res.settings;
      state.draftProviders[pid] = {
        ...getProviderSlot(pid),
        model: res.selected_model || (state.draftProviders[pid] && state.draftProviders[pid].model) || "",
      };
      selectSettingsProvider(pid, false);
      renderModalConnStatus(res);
      renderModelSwitcher();
      showToast(`Подключено (${getProviderDef(pid).label}): ${formatShortModelName(res.selected_model)}`, "ok");
    } else {
      renderModalConnStatus(res);
    }
    renderHeaderAiStatus();
  }

  async function saveSettingsFromModal() {
    if (!api()) return;
    flushCurrentProviderDraft();
    const pid = String(state.editingProvider || state.settings.active_provider || "local").toLowerCase();
    const activeDraft = getEditingProviderDraft(pid);

    const providersPatch = {};
    for (const pdef of getProviderDefs()) {
      const d = getEditingProviderDraft(pdef.id);
      providersPatch[pdef.id] = {
        base_url: d.base_url,
        api_key: d.api_key,
        model: d.model,
        models_cache: Array.isArray(d.models_cache) ? d.models_cache : [],
      };
    }

    if ($("set-dict-add-input") && $("set-dict-add-input").value.trim()) {
      addCustomDictTerms($("set-dict-add-input").value);
    }
    const rawDict = ($("set-custom-dict") ? $("set-custom-dict").value : "") || "";
    const terms = rawDict.split(/[,;\n\r]+/).map((s) => s.trim()).filter(Boolean);
    const patch = {
      active_provider: pid,
      providers: providersPatch,
      base_url: activeDraft.base_url,
      api_key: activeDraft.api_key,
      model: activeDraft.model,
      timeout: Number($("set-timeout").value || 120),
      batch_size: Number($("set-batch").value || 25),
      ai_concurrency: Number($("set-concurrency").value || 1),
      auto_connect: $("set-autoconnect").checked,
      fast_no_think: $("set-fast-nothink").checked,
      verify_review_edits: $("set-verify-review").checked,
      ai_arbiter_enabled: $("set-ai-arbiter") ? $("set-ai-arbiter").checked : true,
      check_updates_on_start: $("set-check-updates") ? $("set-check-updates").checked : true,
      backup_source: $("set-backup-source") ? $("set-backup-source").checked : true,
      save_mode: state.saveMode,
      use_ai: $("chk-use-ai").checked,
    };
    const res = await api().save_settings(patch);
    if (api().save_custom_dictionary) {
      const dres = await api().save_custom_dictionary(terms);
      if (dres && dres.ok && res && res.settings) {
        res.settings.custom_dictionary = dres.custom_terms || terms;
      }
    }
    if (res && res.ok) {
      state.settings = res.settings;
      state.connection = res.connection || state.connection;
      if (Array.isArray(res.models)) state.models = res.models;
      if (Array.isArray(res.models_meta)) state.modelsMeta = res.models_meta;
      if (res.active_pricing) state.activePricing = res.active_pricing;
      syncTaskControlsUI();
      updateLibraryDirLabels();
      renderHeaderAiStatus();
      renderModelSwitcher();
      closeSettingsModal();
      showToast("Настройки сохранены", "ok");
    }
  }

  // Запуск с pre-flight проверкой
  function currentRunOptions() {
    const checkpointAction = state.checkpointAction || "resume";
    return {
      item_id: state.activeId || "",
      checkpoint_action: checkpointAction,
      use_ai: $("chk-use-ai").checked,
      fix_encoding: $("chk-encoding").checked,
      fix_structure: $("chk-structure").checked,
      fix_typography: $("chk-typography").checked,
      ai_metadata: $("chk-ai-meta").checked,
      ai_headings: $("chk-ai-headings").checked,
      ai_ocr: $("chk-ai-ocr").checked,
      ai_proofread: $("chk-ai-proofread").checked,
      proofread_mode: state.settings.proofread_mode || "smart",
      fast_no_think: state.settings.fast_no_think !== false,
      verify_review_edits: state.settings.verify_review_edits !== false,
      ai_arbiter_enabled: state.settings.ai_arbiter_enabled !== false,
      ai_concurrency: Number(state.settings.ai_concurrency || 1),
      save_mode: state.saveMode,
    };
  }

  async function handleRunClick() {
    if (!api() || state.running) return;
    const opts = currentRunOptions();
    const pf = await api().preflight_check(opts);
    if (!pf.ok && pf.reason === "empty") {
      showToast(pf.message, "warn");
      return;
    }
    if (!pf.ready) {
      $("preflight-title").textContent = pf.title || "ИИ не подключён";
      $("preflight-msg").textContent = pf.message || "";
      $("modal-preflight").classList.remove("hidden");
      return;
    }
    state.libraryOpen = false;
    await api().start_processing(opts, false);
    state.checkpointAction = "resume";
  }

  async function triggerPickFiles() {
    if (!api()) return;
    const res = await api().pick_files();
    if (res && !res.cancelled && res.added > 0) {
      state.libraryOpen = false;
      state.lastRunResult = null;
      state.workspaceForceReview = false;
      state.queue = res.queue || [];
      state.activeId = res.active_id;
      renderQueue();
      if (res.preview && res.preview.ok) applyPreviewPayload(res.preview);
      else clearPreview(false);
      showToast(`Добавлено книг: ${res.added}`, "ok");
    }
  }

  async function triggerPickFolder() {
    if (!api()) return;
    const res = await api().pick_folder();
    if (res && !res.cancelled) {
      if (res.added > 0) {
        state.libraryOpen = false;
        state.lastRunResult = null;
        state.workspaceForceReview = false;
      }
      state.queue = res.queue || [];
      state.activeId = res.active_id;
      renderQueue();
      if (res.preview && res.preview.ok) applyPreviewPayload(res.preview);
      else if (res.added > 0) clearPreview(false);
      if (res.added > 0) showToast(`Добавлено из папки: ${res.added}`, "ok");
      else showToast("Поддерживаемых книг в папке не найдено", "warn");
    }
  }

  async function executeClearQueue() {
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
  function bindEvents() {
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
        if (state.running) {
          showToast("Дождитесь завершения обработки", "info");
          return;
        }
        if (state.queue.length > 0 || state.activePreview) {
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
        renderLibraryShelf();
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

    $("chk-use-ai").addEventListener("change", async () => {
      state.settings.use_ai = $("chk-use-ai").checked;
      renderHeaderAiStatus();
      syncIdleStepper();
      if (api()) await api().save_settings({ use_ai: state.settings.use_ai });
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

    // Навигация «Список / В тексте», статистика и меню «⋯»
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
      renderEditsFeed();
    });
    $("btn-clear-search").addEventListener("click", () => {
      $("edit-search").value = "";
      state.editQuery = "";
      state.editsVisibleLimit = 50;
      updateSearchUI();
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
        refreshLibraryQuiet();
        showToast(res.message || "Сохранено", "ok", {
          label: "Открыть папку",
          onClick: () => api() && api().open_item_folder(idNow),
        });
      } else {
        showToast((res && res.message) || "Не удалось сохранить", "warn");
      }
    };
    $("btn-save-book").addEventListener("click", saveCurrent);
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
          if (full && full.ok) applyPreviewPayload(full);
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
            if (full && full.ok) applyPreviewPayload(full);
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
    });

    initSplitter();
  }

  let uiInitialized = false;
  function initUiOnce() {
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

  let backendConnected = false;
  async function bootstrap() {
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
    state.queue = init.queue || [];
    state.library = Array.isArray(init.library) ? init.library : [];
    state.activeId = init.active_id || null;

    setSaveMode(state.settings.save_mode || "library", false);
    updateLibraryDirLabels();
    renderLibraryShelf();
    $("chk-use-ai").checked = Boolean(state.settings.use_ai);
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
})();
