/* Модуль usage.js — окно «Расходы»: сумма за период, столбчатый график, таблицы по книгам и моделям.
   Данные берутся из журнала расходов (usage_ledger) через api().get_usage_stats. */
"use strict";

import { $ } from "./state.js";
import { api } from "./api.js";
import { escapeHtml, formatCostUsdShort, formatTokensCompact } from "./utils.js";
import { getLang, t } from "./i18n.js";

const MONTHS_RU = ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"];
const MONTHS_EN = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const SVG_NS = "http://www.w3.org/2000/svg";

function monthsShort() {
  return getLang() === "en" ? MONTHS_EN : MONTHS_RU;
}

const view = {
  period: "30d",
  tab: "books",
  bookId: "",
  bookTitle: "",
  sort: "cost", // cost | date
  data: null,
  seq: 0,
};

function fmtMoney(v) {
  const n = Number(v) || 0;
  if (n <= 0) return "$0.00";
  return formatCostUsdShort(n, false) || "$0.00";
}

// Сводка над таблицей: короткая запись («12k», «1,05M»).
function fmtTokens(n) {
  return formatTokensCompact(n);
}

// Колонки таблиц: везде точное число с разделителем разрядов, чтобы значения были одного формата
// и сравнимы между собой (раньше смешивались «850», «1,5k» и «12k»).
function fmtTokensCell(n) {
  const v = Math.max(0, Math.round(Number(n) || 0));
  try {
    return v.toLocaleString(getLang() === "en" ? "en-US" : "ru-RU");
  } catch (_e) {
    return String(v);
  }
}

function tzOffsetMin() {
  return -new Date().getTimezoneOffset();
}

// «2026-03-09» → «9 мар», «2026-03» → «мар 2026»
function labelShort(label, bucket) {
  const m = /^(\d{4})-(\d{2})(?:-(\d{2}))?$/.exec(String(label || ""));
  if (!m) return String(label || "");
  const mon = monthsShort()[Number(m[2]) - 1] || m[2];
  if (bucket === "month" || !m[3]) return `${mon} ${m[1]}`;
  return `${Number(m[3])} ${mon}`;
}

function labelLong(label, bucket) {
  if (bucket === "week") return t("usage.weekFrom", { date: labelShort(label, "day") });
  return labelShort(label, bucket);
}

function fmtDate(ms) {
  if (!ms) return "";
  const d = new Date(ms);
  return `${d.getDate()} ${monthsShort()[d.getMonth()]} ${d.getFullYear()}`;
}

function niceMax(v) {
  if (v <= 0) return 1;
  const pow = 10 ** Math.floor(Math.log10(v));
  const f = v / pow;
  const step = f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10;
  return step * pow;
}

function showTooltip(html, clientX, clientY) {
  const tip = $("usage-tooltip");
  if (!tip) return;
  tip.innerHTML = html;
  tip.classList.remove("hidden");
  const host = tip.parentElement.getBoundingClientRect();
  const tw = tip.offsetWidth;
  const th = tip.offsetHeight;
  let x = clientX - host.left - tw / 2;
  x = Math.max(4, Math.min(x, host.width - tw - 4));
  const y = Math.max(4, clientY - host.top - th - 12);
  tip.style.left = `${x}px`;
  tip.style.top = `${y}px`;
}

function hideTooltip() {
  const tip = $("usage-tooltip");
  if (tip) tip.classList.add("hidden");
}

function renderChart() {
  const host = $("usage-chart");
  if (!host) return;
  host.textContent = "";
  hideTooltip();
  const data = view.data;
  if (!data) return;
  if (!data.total || !data.total.events) {
    host.innerHTML = `<div class="usage-empty">${escapeHtml(t("usage.empty"))}</div>`;
    return;
  }
  const series = Array.isArray(data.series) ? data.series : [];
  const W = Math.max(320, host.clientWidth || 640);
  const H = 150;
  const padL = 44;
  const padR = 6;
  const padT = 8;
  const padB = 20;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const maxVal = niceMax(Math.max(0, ...series.map((s) => Number(s.cost_usd) || 0)));

  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("width", "100%");
  svg.setAttribute("height", String(H));
  svg.setAttribute("class", "usage-svg");

  // Сетка и подписи оси
  [0, 0.5, 1].forEach((k) => {
    const y = padT + plotH * (1 - k);
    const line = document.createElementNS(SVG_NS, "line");
    line.setAttribute("x1", String(padL));
    line.setAttribute("x2", String(W - padR));
    line.setAttribute("y1", String(y));
    line.setAttribute("y2", String(y));
    line.setAttribute("class", k === 0 ? "usage-axis" : "usage-grid");
    svg.appendChild(line);
    const t = document.createElementNS(SVG_NS, "text");
    t.setAttribute("x", String(padL - 6));
    t.setAttribute("y", String(y + 3));
    t.setAttribute("text-anchor", "end");
    t.setAttribute("class", "usage-tick");
    t.textContent = k === 0 ? "$0" : fmtMoney(maxVal * k);
    svg.appendChild(t);
  });

  const n = series.length || 1;
  const slot = plotW / n;
  const barW = Math.max(2, Math.min(28, slot * 0.68));
  const labelEvery = Math.max(1, Math.ceil(n / Math.max(2, Math.floor(plotW / 64))));

  series.forEach((s, i) => {
    const cost = Number(s.cost_usd) || 0;
    const cx = padL + slot * i + slot / 2;
    // Прозрачная зона наведения на весь слот
    const hit = document.createElementNS(SVG_NS, "rect");
    hit.setAttribute("x", String(padL + slot * i));
    hit.setAttribute("y", String(padT));
    hit.setAttribute("width", String(slot));
    hit.setAttribute("height", String(plotH));
    hit.setAttribute("class", "usage-hit");
    svg.appendChild(hit);

    const h = cost > 0 ? Math.max(2, (cost / maxVal) * plotH) : 0;
    const bar = document.createElementNS(SVG_NS, "rect");
    bar.setAttribute("x", String(cx - barW / 2));
    bar.setAttribute("y", String(padT + plotH - h));
    bar.setAttribute("width", String(barW));
    bar.setAttribute("height", String(h));
    bar.setAttribute("rx", "2");
    bar.setAttribute("class", "usage-bar");
    bar.style.setProperty("--i", String(Math.min(i, 40)));
    svg.appendChild(bar);

    const onMove = (ev) => {
      bar.classList.add("is-hover");
      showTooltip(
        `<strong>${escapeHtml(labelLong(s.label, data.bucket))}</strong><span>${escapeHtml(fmtMoney(cost))}</span>`,
        ev.clientX,
        ev.clientY
      );
    };
    const onLeave = () => {
      bar.classList.remove("is-hover");
      hideTooltip();
    };
    hit.addEventListener("mousemove", onMove);
    hit.addEventListener("mouseenter", onMove);
    hit.addEventListener("mouseleave", onLeave);

    if (i % labelEvery === 0) {
      const t = document.createElementNS(SVG_NS, "text");
      t.setAttribute("x", String(cx));
      t.setAttribute("y", String(H - 5));
      t.setAttribute("text-anchor", "middle");
      t.setAttribute("class", "usage-tick");
      t.textContent = labelShort(s.label, data.bucket);
      svg.appendChild(t);
    }
  });
  host.appendChild(svg);
}

function renderTotal() {
  const data = view.data;
  const valEl = $("usage-total-value");
  const subEl = $("usage-total-sub");
  if (!valEl || !subEl) return;
  if (!data) {
    valEl.textContent = "—";
    subEl.textContent = "";
    return;
  }
  const tData = data.total || {};
  valEl.textContent = fmtMoney(tData.cost_usd);
  const parts = [];
  if (tData.requests) parts.push(t("usage.tokensUnit", { tokens: fmtTokens((tData.tokens_in || 0) + (tData.tokens_out || 0)) }));
  if (tData.requests) parts.push(t("usage.requestsUnit", { count: tData.requests }));
  if (tData.estimated_cost_usd > 0) parts.push(t("usage.estimatedPart", { cost: fmtMoney(tData.estimated_cost_usd) }));
  if (tData.unknown_cost_events > 0) parts.push(t("usage.unknownPart", { count: tData.unknown_cost_events }));
  subEl.textContent = parts.join(" · ");
}

function costCell(row) {
  const unknownOnly = !(row.cost_usd > 0) && row.unknown_cost_events > 0;
  if (unknownOnly) return `<span class="usage-muted" title="${escapeHtml(t("usage.unknownCostTitle"))}">—</span>`;
  const est = row.has_estimate
    ? ` <span class="usage-est" title="${escapeHtml(t("usage.estBadgeTitle"))}">${escapeHtml(t("usage.estBadge"))}</span>`
    : "";
  return `${escapeHtml(fmtMoney(row.cost_usd))}${est}`;
}

function renderTable() {
  const host = $("usage-table");
  if (!host) return;
  const data = view.data;
  if (!data || !data.total || !data.total.events) {
    host.innerHTML = "";
    return;
  }
  if (view.tab === "models") {
    const rows = (data.models || [])
      .map(
        (r) => `<tr>
          <td class="usage-cell-main">${escapeHtml(r.model || "—")}<span class="usage-sub">${escapeHtml(r.provider || "")}</span></td>
          <td class="usage-num">${escapeHtml(fmtTokensCell(r.tokens_in))}</td>
          <td class="usage-num">${escapeHtml(fmtTokensCell(r.tokens_out))}</td>
          <td class="usage-num">${escapeHtml(fmtTokensCell(r.tokens_cached))}</td>
          <td class="usage-num usage-cost">${costCell(r)}</td>
        </tr>`
      )
      .join("");
    host.innerHTML = `<table class="usage-table">
      <thead><tr><th>${escapeHtml(t("usage.colModel"))}</th><th class="usage-num">${escapeHtml(t("usage.colIn"))}</th><th class="usage-num">${escapeHtml(t("usage.colOut"))}</th><th class="usage-num">${escapeHtml(t("usage.colCache"))}</th><th class="usage-num">${escapeHtml(t("usage.colSum"))}</th></tr></thead>
      <tbody>${rows}</tbody></table>`;
    return;
  }
  const books = [...(data.books || [])];
  if (view.sort === "date") books.sort((a, b) => (b.last_ts || 0) - (a.last_ts || 0));
  const rows = books
    .map(
      (r) => `<tr class="usage-row-book" data-usage-book="${escapeHtml(r.book_id)}" tabindex="0" title="${escapeHtml(t("usage.rowBookTitle"))}">
        <td class="usage-cell-main">${escapeHtml(r.title || t("lib.untitled"))}<span class="usage-sub">${escapeHtml(fmtDate(r.last_ts))}</span></td>
        <td class="usage-num">${r.edits ? escapeHtml(String(r.edits)) : "—"}</td>
        <td class="usage-num">${escapeHtml(fmtTokensCell((r.tokens_in || 0) + (r.tokens_out || 0)))}</td>
        <td class="usage-num usage-cost">${costCell(r)}</td>
      </tr>`
    )
    .join("");
  host.innerHTML = `<table class="usage-table">
    <thead><tr>
      <th aria-sort="${view.sort === "date" ? "descending" : "none"}">${escapeHtml(t("usage.colBook"))}<button class="usage-sort${view.sort === "date" ? " is-active" : ""}" type="button" data-usage-sort="date" title="${escapeHtml(t("usage.colDateTitle"))}" aria-pressed="${String(view.sort === "date")}">${escapeHtml(t("usage.colDate"))}</button></th>
      <th class="usage-num">${escapeHtml(t("usage.colEdits"))}</th>
      <th class="usage-num" title="${escapeHtml(t("usage.colTokensTitle"))}">${escapeHtml(t("usage.colTokens"))}</th>
      <th class="usage-num" aria-sort="${view.sort === "cost" ? "descending" : "none"}"><button class="usage-sort${view.sort === "cost" ? " is-active" : ""}" type="button" data-usage-sort="cost" title="${escapeHtml(t("usage.colSumTitle"))}" aria-pressed="${String(view.sort === "cost")}">${escapeHtml(t("usage.colSum"))}</button></th>
    </tr></thead>
    <tbody>${rows}</tbody></table>`;
}

function renderChip() {
  const chip = $("usage-book-chip");
  if (!chip) return;
  chip.classList.toggle("hidden", !view.bookId);
  if (view.bookId) {
    const title = view.data && view.data.book_title ? view.data.book_title : view.bookTitle;
    $("usage-book-chip-text").textContent = t("usage.chipPrefix", { title: title || "—" });
  }
}

function syncControls() {
  document.querySelectorAll("[data-usage-period]").forEach((b) => {
    const on = b.dataset.usagePeriod === view.period;
    b.classList.toggle("is-active", on);
    b.setAttribute("aria-selected", String(on));
  });
  document.querySelectorAll("[data-usage-tab]").forEach((b) => {
    const on = b.dataset.usageTab === view.tab;
    b.classList.toggle("is-active", on);
    b.setAttribute("aria-selected", String(on));
  });
}

async function loadUsage() {
  const seq = ++view.seq;
  const a = api();
  if (!a || !a.get_usage_stats) return;
  let res;
  try {
    res = await a.get_usage_stats({
      period: view.period,
      tz_offset_min: tzOffsetMin(),
      book_id: view.bookId,
    });
  } catch (_) {
    res = null;
  }
  if (seq !== view.seq) return; // пришёл более новый запрос
  if (!res || !res.ok) {
    view.data = null;
    $("usage-total-value").textContent = "—";
    $("usage-total-sub").textContent = (res && res.message) || t("usage.loadError");
    $("usage-chart").innerHTML = "";
    $("usage-table").innerHTML = "";
    return;
  }
  view.data = res;
  renderChip();
  renderTotal();
  renderChart();
  renderTable();
}

export function rerenderUsageIfOpen() {
  if (!isUsageModalOpen() || !view.data) return;
  renderChip();
  renderTotal();
  renderChart();
  renderTable();
}

export function openUsageModal(bookId = "", bookTitle = "") {
  view.bookId = String(bookId || "");
  view.bookTitle = String(bookTitle || "");
  if (view.bookId) view.tab = "models";
  syncControls();
  renderChip();
  $("modal-usage").classList.remove("hidden");
  // Размер графика известен только после показа окна
  requestAnimationFrame(() => loadUsage());
}

export function closeUsageModal() {
  const m = $("modal-usage");
  if (m) m.classList.add("hidden");
  hideTooltip();
  view.seq += 1;
}

export function isUsageModalOpen() {
  const m = $("modal-usage");
  return Boolean(m && !m.classList.contains("hidden"));
}

export function initUsageUi() {
  const btn = $("btn-open-usage");
  if (btn) btn.addEventListener("click", () => openUsageModal());
  const close = $("btn-close-usage");
  if (close) close.addEventListener("click", closeUsageModal);
  const modal = $("modal-usage");
  if (modal) {
    modal.addEventListener("click", (e) => {
      if (e.target === modal) closeUsageModal();
    });
  }
  document.querySelectorAll("[data-usage-period]").forEach((b) => {
    b.addEventListener("click", () => {
      view.period = b.dataset.usagePeriod;
      syncControls();
      loadUsage();
    });
  });
  document.querySelectorAll("[data-usage-tab]").forEach((b) => {
    b.addEventListener("click", () => {
      view.tab = b.dataset.usageTab;
      syncControls();
      renderTable();
    });
  });
  const clear = $("btn-usage-chip-clear");
  if (clear) {
    clear.addEventListener("click", () => {
      view.bookId = "";
      view.bookTitle = "";
      view.tab = "books";
      syncControls();
      renderChip();
      loadUsage();
    });
  }
  const table = $("usage-table");
  if (table) {
    const pickBook = (row) => {
      const id = row && row.dataset.usageBook;
      if (!id) return;
      view.bookId = id;
      view.bookTitle = (row.querySelector(".usage-cell-main") || {}).firstChild?.textContent || "";
      view.tab = "models";
      syncControls();
      loadUsage();
    };
    table.addEventListener("click", (e) => {
      const sortBtn = e.target.closest("[data-usage-sort]");
      if (sortBtn) {
        view.sort = sortBtn.dataset.usageSort;
        renderTable();
        return;
      }
      pickBook(e.target.closest("[data-usage-book]"));
    });
    table.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" && e.key !== " ") return;
      const row = e.target.closest("[data-usage-book]");
      if (!row) return;
      e.preventDefault();
      pickBook(row);
    });
  }
  let resizeTimer = 0;
  window.addEventListener("resize", () => {
    if (!isUsageModalOpen()) return;
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(renderChart, 120);
  });
}
