/* Модуль reviewmode.js — «Режим проверки»: полноэкранное потоковое принятие спорных правок по книгам
   очереди (по одной правке, клавиши A/R/S, автопереход между книгами). Логика потока — reviewflow.js.
   Решения сразу уходят на сервер существующими API (accept_edits_batch / restore_decisions_batch). */
"use strict";

import { $, state } from "./state.js";
import { api } from "./api.js";
import { escapeHtml } from "./utils.js";
import { t } from "./i18n.js";
import { icon } from "./icons.js";
import * as flow from "./reviewflow.js";

let hooks = { toast: () => {}, renderQueue: () => {}, restoreActive: async () => {}, saveReady: () => {} };
let root = null;
let sess = null;
let loading = false;
let closing = false;
let cancelled = false;
let saved = null;
let baseCounts = new Map();
let lastLeft = new Map();
let flashTimer = null;

export function syncReviewModeButton() {
  const btn = $("btn-review-mode");
  if (!btn) return;
  const n = flow.reviewableTotal(state.queue);
  btn.classList.toggle("hidden", n < 1);
  btn.textContent = t("rvm.btn", { n });
}

export function isReviewModeOpen() {
  return Boolean(root);
}

function reducedMotion() {
  return typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function queueItem(id) {
  return (state.queue || []).find((q) => q && q.id === id);
}

/** Счётчик очереди = то, что не решено на сервере: нерешённые и пропущенные + правки вне потока. */
function syncCounts() {
  if (!sess) return;
  for (const b of sess.books) {
    const it = queueItem(b.id);
    if (!it || !b.loaded) continue;
    const c = flow.bookCounts(b);
    it.pending_review_count = (baseCounts.get(b.id) || 0) + c.pending + c.skipped;
  }
}

function buildShell() {
  const el = document.createElement("div");
  el.className = "rm-root";
  el.setAttribute("role", "dialog");
  el.setAttribute("aria-modal", "true");
  el.setAttribute("aria-label", t("rvm.title"));
  el.innerHTML = `
    <div class="rm-progress" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0" aria-label="${escapeHtml(t("rvm.progress"))}"><i data-rm-bar></i></div>
    <div class="rm-top">
      <h2 class="rm-title">${escapeHtml(t("rvm.title"))}</h2>
      <span class="rm-total" data-rm-total></span>
      <button type="button" class="btn btn-ghost btn-sm" data-rm-act="exit" aria-label="${escapeHtml(t("rvm.exitAria"))}">${escapeHtml(t("rvm.exit"))}<kbd>Esc</kbd></button>
    </div>
    <div class="rm-body">
      <ul class="rm-rail" data-rm-rail aria-label="${escapeHtml(t("rvm.books"))}"></ul>
      <div class="rm-stage-wrap">
        <div class="rm-flash" data-rm-flash role="status" aria-live="polite"></div>
        <div class="rm-stage" data-rm-stage tabindex="-1" aria-live="polite" aria-atomic="true"></div>
      </div>
    </div>
    <div class="rm-hints" data-rm-hints></div>`;
  document.body.appendChild(el);
  return el;
}

function hintsHtml() {
  const k = (s) => `<kbd>${escapeHtml(s)}</kbd>`;
  return [
    `${k("A")}${t("rvm.hintAccept")}`, `${k("R")}${t("rvm.hintReject")}`, `${k("S")}${t("rvm.hintSkip")}`,
    `<kbd class="rm-arrows">${icon("back", "xs")}</kbd><kbd class="rm-arrows is-fwd">${icon("back", "xs")}</kbd>${t("rvm.hintNav")}`,
    `${k("Ctrl Z")}${t("rvm.hintUndo")}`, `${k("Esc")}${t("rvm.hintExit")}`,
  ].map((h) => `<span>${h}</span>`).join("");
}

function railBuild() {
  const rail = root.querySelector("[data-rm-rail]");
  rail.innerHTML = sess.books.map((b, i) => `
    <li><button type="button" class="rm-book" data-rm-book="${i}">
      <span class="rm-book-main"><span class="rm-book-title">${escapeHtml(b.title || t("rvm.untitled"))}</span><span class="rm-book-author">${escapeHtml(b.author || "")}</span></span>
      <span class="rm-count" data-rm-count></span>
    </button></li>`).join("");
  lastLeft = new Map();
}
function renderRail() {
  const items = flow.railItems(sess);
  const nodes = root.querySelectorAll("[data-rm-book]");
  items.forEach((it, i) => {
    const btn = nodes[i];
    if (!btn) return;
    btn.classList.toggle("is-active", it.active);
    btn.classList.toggle("is-done", it.done);
    btn.classList.toggle("is-loading", Boolean(it.loading));
    if (it.active) btn.setAttribute("aria-current", "true"); else btn.removeAttribute("aria-current");
    const cnt = btn.querySelector("[data-rm-count]");
    cnt.innerHTML = it.done ? icon("check", "xs") : String(it.left);
    btn.setAttribute("aria-label", `${it.title}: ${it.done ? t("rvm.bookDone") : t("rvm.bookLeft", { n: it.left })}`);
    if (lastLeft.has(it.id) && lastLeft.get(it.id) !== it.left) {
      cnt.classList.remove("is-bump");
      void cnt.offsetWidth;
      cnt.classList.add("is-bump");
    }
    lastLeft.set(it.id, it.left);
    if (it.active && btn.scrollIntoView) btn.scrollIntoView({ block: "nearest" });
  });
}

function renderProgress() {
  const tot = flow.totals(sess);
  const handled = tot.total - tot.pending;
  const frac = tot.total ? handled / tot.total : 1;
  root.querySelector("[data-rm-bar]").style.transform = `scaleX(${frac})`;
  const bar = root.querySelector(".rm-progress");
  bar.setAttribute("aria-valuenow", String(Math.round(frac * 100)));
  root.querySelector("[data-rm-total]").textContent = t("rvm.handled", { done: handled, total: tot.total });
}

function kindLabel(kind) {
  const key = `rev.kind${String(kind || "edit").replace(/^./, (m) => m.toUpperCase())}`;
  const v = t(key);
  return v === key ? t("rev.kindOther") : v;
}

function flowLabel(f) {
  if (f === "accepted") return t("rvm.stAccepted");
  if (f === "rejected") return t("rvm.stRejected");
  if (f === "skipped") return t("rvm.stSkipped");
  return "";
}

function cardHtml(book, c, dir) {
  const before = c.sentence_before_html || c.before_html || escapeHtml(c.sentence_before || c.before || "");
  const after = c.sentence_after_html || c.after_html || escapeHtml(c.sentence_after || c.after || "");
  const same = flow.sameCategory(sess);
  const nBook = flow.pendingIds(book).length;
  const pos = flow.position(sess);
  const ctxB = c.context_before ? `<p class="rm-ctx">${escapeHtml(c.context_before)}</p>` : "";
  const ctxA = c.context_after ? `<p class="rm-ctx">${escapeHtml(c.context_after)}</p>` : "";
  const pending = c.flow === "pending";
  const reason = (c.native_skipped && c.native_skipped.reason_text) || c.reason || c.summary || "";
  const st = flowLabel(c.flow);
  return `<article class="rm-card is-in-${dir}" data-edit-id="${escapeHtml(c.id)}">
    <div class="rm-content">
    <header class="rm-meta">
      <span class="rm-where">${escapeHtml(book.title || "")}${c.chapter ? `<span> · ${escapeHtml(c.chapter)}</span>` : ""}</span>
      ${st ? `<span class="rm-state">${escapeHtml(st)}</span>` : ""}
    </header>
    ${ctxB}
    <div class="rm-diff">
      <section class="rm-col"><span class="rm-lbl">${escapeHtml(t("rev.diffBefore"))}</span><div class="rm-txt">${before || "—"}</div></section>
      <section class="rm-col"><span class="rm-lbl">${escapeHtml(t("rvm.after"))}</span><div class="rm-txt">${after || "—"}</div></section>
    </div>
    ${ctxA}
    <p class="rm-reason"><span>${escapeHtml(kindLabel(c.kind))}</span>${reason ? ` · ${escapeHtml(reason)}` : ""}</p>
    </div>
    <footer class="rm-foot">
    <div class="rm-actions">
      <button type="button" class="btn btn-primary" data-rm-act="accept" aria-keyshortcuts="A">${escapeHtml(t("rev.accept"))}<kbd>A</kbd></button>
      <button type="button" class="btn btn-secondary" data-rm-act="reject" aria-keyshortcuts="R">${escapeHtml(t("rev.reject"))}<kbd>R</kbd></button>
      <button type="button" class="btn btn-secondary" data-rm-act="skip" aria-keyshortcuts="S"${pending ? "" : " disabled"}>${escapeHtml(t("rvm.skip"))}<kbd>S</kbd></button>
      <span class="rm-sp"></span>
      <button type="button" class="btn btn-ghost btn-sm" data-rm-act="undo" aria-keyshortcuts="Control+Z"${sess.undo.length ? "" : " disabled"}>${escapeHtml(t("rev.undo"))}</button>
    </div>
    <div class="rm-actions is-secondary">
      <button type="button" class="btn btn-ghost btn-sm" data-rm-act="same"${same.ids.length > 1 ? "" : " disabled"}>${escapeHtml(t("rvm.acceptSame", { n: same.ids.length }))}</button>
      <button type="button" class="btn btn-ghost btn-sm" data-rm-act="book"${nBook ? "" : " disabled"}>${escapeHtml(t("rvm.acceptBook", { n: nBook }))}</button>
    </div>
    <div class="rm-nav">
      <button type="button" class="btn btn-ghost btn-sm" data-rm-act="prev" aria-label="${escapeHtml(t("rvm.prev"))}">${icon("back", "xs")}</button>
      <span data-rm-pos>${escapeHtml(t("rvm.pos", { i: pos.index, n: pos.total }))}</span>
      <button type="button" class="btn btn-ghost btn-sm is-fwd" data-rm-act="next" aria-label="${escapeHtml(t("rvm.next"))}">${icon("back", "xs")}</button>
    </div>
    </footer>
  </article>`;
}
function doneHtml() {
  const tot = flow.totals(sess);
  const anyHandled = tot.accepted + tot.rejected > 0;
  return `<section class="rm-done">
    <h3>${escapeHtml(t("rvm.doneTitle"))}</h3>
    <p>${escapeHtml(tot.skipped ? t("rvm.doneSkipped", { n: tot.skipped }) : t("rvm.doneAll"))}</p>
    <div class="rm-stats">
      <div class="rm-stat"><b>${tot.accepted}</b><span>${escapeHtml(t("rvm.stAccepted"))}</span></div>
      <div class="rm-stat"><b>${tot.rejected}</b><span>${escapeHtml(t("rvm.stRejected"))}</span></div>
      <div class="rm-stat"><b>${tot.skipped}</b><span>${escapeHtml(t("rvm.stSkipped"))}</span></div>
    </div>
    <div class="rm-actions">
      <button type="button" class="btn btn-primary" data-rm-act="save"${anyHandled || tot.total ? "" : " disabled"}>${escapeHtml(t("rvm.saveReady"))}</button>
      ${tot.skipped ? `<button type="button" class="btn btn-secondary" data-rm-act="requeue">${escapeHtml(t("rvm.toSkipped", { n: tot.skipped }))}</button>` : ""}
      <button type="button" class="btn btn-secondary" data-rm-act="exit">${escapeHtml(t("rvm.exit"))}</button>
    </div>
  </section>`;
}

function waitHtml() {
  return `<section class="rm-wait" role="status">
    <span class="rm-spin" aria-hidden="true"></span>
    <p data-rm-wait-text></p>
    <div class="rm-wbar"><i data-rm-wait-bar></i></div>
    <div class="rm-skel" aria-hidden="true"><i></i><i></i><i></i></div>
  </section>`;
}

function renderWaitProgress() {
  const text = root && root.querySelector("[data-rm-wait-text]");
  if (!text) return;
  const total = totalBooks;
  const done = settled;
  text.textContent = t("rvm.loading", { done, total });
  root.querySelector("[data-rm-wait-bar]").style.transform = `scaleX(${total ? done / total : 1})`;
}

function renderStage(dir = "next") {
  const stage = root.querySelector("[data-rm-stage]");
  if (flow.isFinished(sess)) {
    stage.innerHTML = doneHtml();
  } else {
    const { book, edit } = flow.current(sess);
    if (sess.waiting || !edit) {
      stage.innerHTML = waitHtml();
      renderWaitProgress();
    } else {
      stage.innerHTML = cardHtml(book, edit, dir);
    }
  }
  renderRail();
  renderProgress();
  const primary = stage.querySelector("[data-rm-act=accept]") || stage.querySelector("[data-rm-act=save]");
  if (primary) primary.focus({ preventScroll: true });
}

function showFlash(text) {
  const el = root && root.querySelector("[data-rm-flash]");
  if (!el) return;
  el.textContent = text;
  el.classList.add("is-on");
  clearTimeout(flashTimer);
  flashTimer = setTimeout(() => el.classList.remove("is-on"), 2600);
}

function bookSummary(book) {
  const c = flow.bookCounts(book);
  return t("rvm.bookSummary", { title: book.title || t("rvm.untitled"), a: c.accepted, r: c.rejected, s: c.skipped });
}

/** Решение по правке (или группе): на сервер сразу, затем автопереход к следующей. */
/** Решения идут строго по очереди: быстрые нажатия A/R не теряются и не обгоняют сервер. */
let chain = Promise.resolve();
function serial(fn) {
  chain = chain.then(fn).catch(() => {});
  return chain;
}

function syncDecisionResult(id, res) {
  if (Array.isArray(res.library)) state.library = res.library;
  const item = queueItem(id);
  if (item && res.updated) item.unsaved = true;
}

function decide(kind, ids) {
  return serial(() => decideNow(kind, ids));
}

async function decideNow(kind, ids) {
  if (loading || !sess || sess.waiting || flow.isFinished(sess)) return;
  const { book, edit } = flow.current(sess);
  if (!book || !edit) return;
  const target = ids || [edit.id];
  const prevBook = sess.b;
  if (kind === "skipped") {
    if (edit.flow !== "pending") { step(1); return; }
    flow.applyFlow(sess, book.id, target, "skipped", null);
  } else {
    try {
      const res = await api().accept_edits_batch(book.id, target, kind);
      if (!res || !res.ok) {
        hooks.toast((res && res.message) || t("rev.saveShortFail"), "warn");
        return;
      }
      syncDecisionResult(book.id, res);
      flow.applyFlow(sess, book.id, target, kind, res.prev_decisions);
    } catch (_e) {
      hooks.toast(t("rev.saveShortFail"), "warn");
      return;
    }
  }
  if (!sess) return;
  syncCounts();
  const closed = flow.remaining(book) === 0;
  const moved = flow.gotoNextPending(sess);
  const finished = !moved && flow.isFinished(sess);
  sess.waiting = !moved && !finished;
  if (closed && (!moved || sess.b !== prevBook)) showFlash(bookSummary(book));
  renderStage(sess.b !== prevBook ? "book" : "next");
}

function undo() {
  return serial(undoNow);
}

async function undoNow() {
  if (loading || !sess || !sess.undo.length) return;
  const entry = sess.undo[sess.undo.length - 1];
  try {
    if (entry.serverPrev) {
      const res = await api().restore_decisions_batch(entry.bookId, entry.serverPrev);
      if (!res || !res.ok) {
        hooks.toast((res && res.message) || t("rev.saveShortFail"), "warn");
        return;
      }
      syncDecisionResult(entry.bookId, res);
    }
    flow.popUndo(sess);
  } catch (_e) {
    hooks.toast(t("rev.saveShortFail"), "warn");
    return;
  }
  if (!sess) return;
  syncCounts();
  renderStage("prev");
}

function step(delta) {
  if (!sess || sess.waiting || !sess.books.length) return;
  const b = sess.b;
  if (flow.move(sess, delta)) renderStage(sess.b !== b ? "book" : delta > 0 ? "next" : "prev");
}

let settled = 0;
let totalBooks = 0;

/** Книга пришла с сервера: подставляем правки; если экран ждал её, сразу показываем. */
function onBookLoaded(item, edits, meta) {
  if (!sess) return;
  settled += 1;
  const ok = Array.isArray(edits);
  if (!ok) failed += 1;
  const before = sess.books.length;
  if (ok) flow.fillBook(sess, item.id, edits); else flow.dropBook(sess, item.id);
  if (ok && meta) flow.setMeta(sess, item.id, meta.book_title, meta.book_author);
  const book = sess.books.find((b) => b.id === item.id);
  if (book) baseCounts.set(item.id, Math.max(0, Number(item.pending_review_count || 0) - book.edits.length));
  if (sess.books.length !== before || (ok && meta && (meta.book_title || meta.book_author))) railBuild();
  if (!sess.waiting && flow.current(sess).edit) {
    renderRail();
    renderProgress();
    updateNavLabel();
    return;
  }
  const cur = flow.current(sess);
  // Порядок очереди важен: пока не пришла книга под указателем, ждём её, а не прыгаем вперёд.
  if (cur.book && !cur.book.loaded) {
    renderWaitProgress();
    renderRail();
    renderProgress();
    return;
  }
  const ready = Boolean(cur.edit && cur.edit.flow === "pending") || flow.gotoNextPending(sess);
  if (ready || flow.isFinished(sess) || !sess.books.length) {
    sess.waiting = false;
    renderStage("book");
  } else {
    renderWaitProgress();
    renderRail();
    renderProgress();
  }
}
let failed = 0;

function updateNavLabel() {
  const el = root && root.querySelector("[data-rm-pos]");
  if (el) el.textContent = t("rvm.pos", flow.position(sess) && { i: flow.position(sess).index, n: flow.position(sess).total });
}

/** Грузим по порядку очереди в 2 потока: первая книга открывает экран, остальные догружаются. */
async function loadBooks(items) {
  let next = 0;
  const worker = async () => {
    while (!cancelled) {
      const k = next++;
      if (k >= items.length) return;
      let edits = null;
      let meta = null;
      try {
        const res = await api().review_stream_edits(items[k].id);
        edits = res && res.ok && Array.isArray(res.edits) ? res.edits : null;
        meta = res && res.ok ? res : null;
      } catch (_e) { edits = null; }
      if (cancelled || !root) return;
      onBookLoaded(items[k], edits, meta);
    }
  };
  await Promise.all([worker(), worker()]);
  if (!cancelled && failed) hooks.toast(t("rvm.loadFailed", { n: failed }), "warn");
}

export async function openReviewMode(queue = state.queue) {
  if (root || closing || !api() || !api().review_stream_edits) return;
  const items = (queue || []).filter(flow.isReviewableBook);
  if (!items.length) { hooks.toast(t("rvm.nothing"), "info"); return; }
  const feed = $("edits-feed");
  const ql = $("queue-list");
  saved = {
    activeId: state.activeId,
    feedScroll: feed ? feed.scrollTop : 0,
    queueScroll: ql ? ql.scrollTop : 0,
    trigger: document.activeElement,
  };
  cancelled = false;
  failed = 0;
  settled = 0;
  totalBooks = items.length;
  baseCounts = new Map();
  root = buildShell();
  root.querySelector("[data-rm-hints]").innerHTML = hintsHtml();
  root.addEventListener("click", onClick);
  document.addEventListener("keydown", onKey, true);
  requestAnimationFrame(() => root && root.classList.add("is-open"));
  sess = flow.createSession(items.map((item) => ({ item, edits: null })));
  sess.waiting = true;
  railBuild();
  renderStage("book");
  await loadBooks(items);
}

export async function closeReviewMode() {
  if (!root || closing) return;
  closing = true;
  await chain;
  const el = root;
  cancelled = true;
  document.removeEventListener("keydown", onKey, true);
  clearTimeout(flashTimer);
  syncCounts();
  const info = saved;
  root = null;
  sess = null;
  loading = false;
  closing = false;
  state.libraryDirty = true;
  try {
    hooks.renderQueue();
    await hooks.restoreActive(info && info.activeId, info);
  } finally {
    el.classList.remove("is-open");
    el.classList.add("is-leaving");
    setTimeout(() => el.remove(), reducedMotion() ? 0 : 220);
    syncReviewModeButton();
    const trg = info && info.trigger;
    if (trg && typeof trg.focus === "function" && document.contains(trg)) trg.focus({ preventScroll: true });
  }
}

function onClick(ev) {
  const book = ev.target.closest("[data-rm-book]");
  if (book && sess) {
    flow.gotoBook(sess, Number(book.dataset.rmBook));
    renderStage("book");
    return;
  }
  const btn = ev.target.closest("[data-rm-act]");
  if (!btn || btn.disabled) return;
  runAction(btn.dataset.rmAct);
}

function runAction(act) {
  if (act === "exit") closeReviewMode();
  else if (!sess) return;
  else if (act === "accept") decide("accepted");
  else if (act === "reject") decide("rejected");
  else if (act === "skip") decide("skipped");
  else if (act === "same") decide("accepted", flow.sameCategory(sess).ids);
  else if (act === "book") { const { book } = flow.current(sess); if (book) decide("accepted", flow.pendingIds(book)); }
  else if (act === "undo") undo();
  else if (act === "prev") step(-1);
  else if (act === "next") step(1);
  else if (act === "requeue") { if (flow.requeueSkipped(sess)) renderStage("book"); }
  else if (act === "save") { closeReviewMode().then(() => hooks.saveReady()); }
}

function onKey(ev) {
  if (!root) return;
  const code = ev.code;
  if (code === "Tab") {
    const f = Array.from(root.querySelectorAll("button:not([disabled])"));
    if (!f.length) return;
    const first = f[0];
    const last = f[f.length - 1];
    if (!root.contains(document.activeElement)) { ev.preventDefault(); first.focus(); }
    else if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
    else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
    return;
  }
  let handled = true;
  if (code === "Escape") closeReviewMode();
  else if (!sess) handled = false;
  else if (ev.ctrlKey && code === "KeyZ") undo();
  else if (ev.ctrlKey || ev.metaKey || ev.altKey) handled = false;
  else if (code === "KeyA") { if (!ev.repeat) decide("accepted"); }
  else if (code === "KeyR") { if (!ev.repeat) decide("rejected"); }
  else if (code === "KeyS") { if (!ev.repeat) decide("skipped"); }
  else if (code === "ArrowLeft") step(-1);
  else if (code === "ArrowRight") step(1);
  else handled = false;
  if (handled) { ev.preventDefault(); ev.stopPropagation(); }
}

export function initReviewMode(h) {
  hooks = { ...hooks, ...h };
  const btn = $("btn-review-mode");
  if (btn) btn.addEventListener("click", () => { openReviewMode(); });
  syncReviewModeButton();
}
