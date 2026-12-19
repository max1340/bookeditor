/* Модуль reviewflow.js — чистая логика «Режима проверки»: поток спорных правок по книгам очереди,
   навигация, решения, отмена и итоги. Без DOM и без обращений к серверу: UI — reviewmode.js. */
"use strict";

/** Имя файла без расширения: пока не пришло настоящее название книги. */
export function stripExt(name) {
  return String(name || "").replace(/\.[A-Za-z0-9]{2,5}$/, "");
}

/** Подставляет название и автора книги с сервера. */
export function setMeta(s, id, title, author) {
  const book = s.books.find((b) => b.id === id);
  if (!book) return;
  if (title) book.title = title;
  if (author) book.author = author;
}

/** Книга участвует в проверке: готова (не в работе, без ошибки) и у неё есть спорные правки. */
export function isReviewableBook(item) {
  if (!item || !item.id) return false;
  if (item.status === "error" || item.status === "running" || item.status === "queued") return false;
  return Number(item.pending_review_count || 0) > 0;
}

/** Сколько всего правок ждёт проверки в очереди (для кнопки входа). */
export function reviewableTotal(queue) {
  let n = 0;
  for (const it of queue || []) if (isReviewableBook(it)) n += Number(it.pending_review_count || 0);
  return n;
}

/** Правка попадает в поток: на проверке, откатываемая, не native_skipped. */
export function isStreamEdit(c) {
  return Boolean(c && c.id && c.decision === "pending" && c.revertible !== false
    && c.p_idx != null && !c.native_skipped);
}

export function editGroupKey(c) {
  return String((c && (c.group_key || c.kind)) || "other");
}

/**
 * Собирает поток: книги в порядке очереди, внутри — правки в порядке книги.
 * books: [{item, edits}]. edits === null/undefined — книга ещё грузится (ожидается
 * item.pending_review_count правок); так режим открывается, не дожидаясь всех книг.
 */
export function buildStream(books) {
  const out = [];
  for (const b of books || []) {
    if (!b || !b.item) continue;
    const loaded = Array.isArray(b.edits);
    const edits = loaded ? b.edits.filter(isStreamEdit).map((c) => ({ ...c, flow: "pending" })) : [];
    if (loaded && !edits.length) continue;
    out.push({
      id: b.item.id,
      title: b.item.title || stripExt(b.item.name),
      author: b.item.author || "",
      loaded,
      expected: loaded ? edits.length : Math.max(1, Number(b.item.pending_review_count || 0)),
      edits,
    });
  }
  return out;
}

export function createSession(books) {
  return { books: buildStream(books), b: 0, i: 0, undo: [], flash: null, waiting: false };
}

/** Книга догружена: подставляет правки. Пустая книга убирается из потока. */
export function fillBook(s, id, edits) {
  const idx = s.books.findIndex((b) => b.id === id);
  if (idx < 0) return false;
  const list = (edits || []).filter(isStreamEdit).map((c) => ({ ...c, flow: "pending" }));
  if (!list.length) return dropBook(s, id);
  const book = s.books[idx];
  book.edits = list;
  book.loaded = true;
  book.expected = list.length;
  return true;
}

/** Убирает книгу из потока (ошибка загрузки или нет правок), сохраняя положение указателя. */
export function dropBook(s, id) {
  const idx = s.books.findIndex((b) => b.id === id);
  if (idx < 0) return false;
  s.books.splice(idx, 1);
  if (idx < s.b) s.b -= 1;
  else if (idx === s.b) s.i = 0;
  if (s.b >= s.books.length) s.b = Math.max(0, s.books.length - 1);
  return true;
}

export function loadedCount(s) {
  return s.books.reduce((n, b) => n + (b.loaded ? 1 : 0), 0);
}

export function current(s) {
  const book = s.books[s.b];
  return book ? { book, edit: book.edits[s.i] || null } : { book: null, edit: null };
}

export function remaining(book) {
  if (!book.loaded) return book.expected;
  return book.edits.reduce((n, c) => n + (c.flow === "pending" ? 1 : 0), 0);
}

export function bookCounts(book) {
  const r = { accepted: 0, rejected: 0, skipped: 0, pending: 0, total: book.edits.length };
  for (const c of book.edits) r[c.flow] += 1;
  return r;
}

export function totals(s) {
  const r = { accepted: 0, rejected: 0, skipped: 0, pending: 0, total: 0 };
  for (const b of s.books) {
    if (!b.loaded) {
      r.pending += b.expected;
      r.total += b.expected;
      continue;
    }
    const c = bookCounts(b);
    for (const k of Object.keys(r)) r[k] += c[k];
  }
  return r;
}

export function isFinished(s) {
  return totals(s).pending === 0;
}

/** Номер правки во всём потоке (для «3 из 120»). */
export function position(s) {
  let before = 0;
  const size = (b) => (b.loaded ? b.edits.length : b.expected);
  for (let k = 0; k < s.b; k++) before += size(s.books[k]);
  return { index: before + s.i + 1, total: s.books.reduce((n, b) => n + size(b), 0) };
}

function flat(s) {
  const out = [];
  s.books.forEach((b, bi) => b.edits.forEach((_c, ei) => out.push([bi, ei])));
  return out;
}

/** Шаг стрелками по всему потоку; на краях остаётся на месте. Возвращает true, если сдвинулись. */
export function move(s, delta) {
  const list = flat(s);
  const at = list.findIndex(([bi, ei]) => bi === s.b && ei === s.i);
  const to = at + delta;
  if (at < 0 || to < 0 || to >= list.length) return false;
  [s.b, s.i] = list[to];
  return true;
}

/** Переход к следующей нерешённой правке: вперёд от текущей, затем с начала. false — не осталось. */
export function gotoNextPending(s) {
  const list = flat(s);
  const at = list.findIndex(([bi, ei]) => bi === s.b && ei === s.i); // -1: указатель на ещё не загруженной книге
  for (let step = 1; step <= list.length; step++) {
    const [bi, ei] = list[(at + step + list.length) % list.length];
    if (s.books[bi].edits[ei].flow === "pending") {
      s.b = bi;
      s.i = ei;
      return true;
    }
  }
  return false;
}

/** Переход к книге из ленты: на первую нерешённую правку или на первую вообще. */
export function gotoBook(s, bookIdx) {
  const book = s.books[bookIdx];
  if (!book || !book.loaded) return false;
  s.b = bookIdx;
  const first = book.edits.findIndex((c) => c.flow === "pending");
  s.i = first >= 0 ? first : 0;
  return true;
}

/** Правки текущей книги той же категории, которые ещё не решены (включая текущую). */
export function sameCategory(s) {
  const { book, edit } = current(s);
  if (!book || !edit) return { key: "", ids: [] };
  const key = editGroupKey(edit);
  return { key, ids: book.edits.filter((c) => c.flow === "pending" && editGroupKey(c) === key).map((c) => c.id) };
}

export function pendingIds(book) {
  return book.edits.filter((c) => c.flow === "pending").map((c) => c.id);
}

/** Применяет решение к списку правок книги локально; undoEntry пишется в журнал отмены. */
export function applyFlow(s, bookId, ids, flow, serverPrev) {
  const book = s.books.find((b) => b.id === bookId);
  if (!book) return null;
  const set = new Set(ids);
  const prevFlow = {};
  for (const c of book.edits) {
    if (!set.has(c.id)) continue;
    prevFlow[c.id] = c.flow;
    c.flow = flow;
  }
  const entry = { bookId, prevFlow, serverPrev: serverPrev && Object.keys(serverPrev).length ? serverPrev : null };
  if (Object.keys(prevFlow).length) s.undo.push(entry);
  return entry;
}

/** Снимает последнее решение локально. Возвращает запись, чтобы UI откатил и сервер. */
export function popUndo(s) {
  const entry = s.undo.pop();
  if (!entry) return null;
  const book = s.books.find((b) => b.id === entry.bookId);
  if (book) {
    for (const c of book.edits) {
      if (entry.prevFlow[c.id] !== undefined) c.flow = entry.prevFlow[c.id];
    }
    const first = book.edits.findIndex((c) => entry.prevFlow[c.id] !== undefined);
    s.b = s.books.indexOf(book);
    s.i = Math.max(0, first);
  }
  return entry;
}

/** Возвращает пропущенные правки в очередь проверки (кнопка «К пропущенным»). */
export function requeueSkipped(s) {
  let n = 0;
  for (const b of s.books) for (const c of b.edits) if (c.flow === "skipped") { c.flow = "pending"; n += 1; }
  if (n) gotoNextPending(s);
  return n;
}

/** Для ленты книг: счётчик «осталось» и признак «книга закончена». */
export function railItems(s) {
  return s.books.map((b, idx) => ({
    id: b.id, title: b.title, author: b.author, left: remaining(b), total: b.loaded ? b.edits.length : b.expected,
    loading: !b.loaded, done: b.loaded && remaining(b) === 0, active: idx === s.b,
  }));
}
