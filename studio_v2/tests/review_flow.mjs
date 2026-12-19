import assert from "node:assert/strict";
import {
  fillBook, dropBook, loadedCount,
  isReviewableBook, reviewableTotal, isStreamEdit, buildStream, createSession, current, move,
  gotoNextPending, gotoBook, sameCategory, pendingIds, applyFlow, popUndo, totals, isFinished,
  position, requeueSkipped, railItems, bookCounts,
} from "../frontend/js/reviewflow.js";

const e = (id, extra = {}) => ({ id, decision: "pending", revertible: true, p_idx: 1, kind: "typography", ...extra });
const books = [
  { item: { id: "A", title: "Книга А", status: "done", pending_review_count: 3 },
    edits: [e("a1"), e("a2", { group_key: "dash" }), e("a3", { decision: "accepted" }), e("a4", { group_key: "dash" }),
      e("a5", { native_skipped: { reason_text: "x" } }), e("a6", { revertible: false })] },
  { item: { id: "B", title: "Книга Б", status: "done", pending_review_count: 1 }, edits: [e("b1")] },
  { item: { id: "C", title: "Пусто", status: "done", pending_review_count: 1 }, edits: [e("c1", { decision: "accepted" })] },
];

// Фильтры
assert.equal(isReviewableBook({ id: "x", status: "done", pending_review_count: 2 }), true);
assert.equal(isReviewableBook({ id: "x", status: "error", pending_review_count: 2 }), false);
assert.equal(isReviewableBook({ id: "x", status: "running", pending_review_count: 2 }), false);
assert.equal(isReviewableBook({ id: "x", status: "done", pending_review_count: 0 }), false);
assert.equal(reviewableTotal([{ id: "1", status: "done", pending_review_count: 2 }, { id: "2", status: "error", pending_review_count: 5 }]), 2);
assert.equal(isStreamEdit(e("z", { native_skipped: {} })), false);
assert.equal(isStreamEdit(e("z", { decision: "rejected" })), false);

// Сборка потока: только pending, откатываемые, не native_skipped; пустые книги отбрасываются
const stream = buildStream(books);
assert.deepEqual(stream.map((b) => [b.id, b.edits.map((c) => c.id)]), [["A", ["a1", "a2", "a4"]], ["B", ["b1"]]]);

const s = createSession(books);
assert.equal(current(s).edit.id, "a1");
assert.deepEqual(position(s), { index: 1, total: 4 });

// Навигация стрелками
assert.equal(move(s, -1), false);
assert.equal(move(s, 1), true);
assert.equal(current(s).edit.id, "a2");
assert.deepEqual(sameCategory(s), { key: "dash", ids: ["a2", "a4"] });
move(s, 2);
assert.equal(current(s).edit.id, "b1");
assert.equal(move(s, 1), false);
gotoBook(s, 0);
assert.equal(current(s).edit.id, "a1");

// Решения + автопереход
applyFlow(s, "A", ["a1"], "accepted", { a1: "pending" });
assert.equal(gotoNextPending(s), true);
assert.equal(current(s).edit.id, "a2");
applyFlow(s, "A", ["a2"], "rejected", {});
applyFlow(s, "A", ["a4"], "skipped", null);
assert.equal(gotoNextPending(s), true);
assert.equal(current(s).book.id, "B");
assert.deepEqual(bookCounts(s.books[0]), { accepted: 1, rejected: 1, skipped: 1, pending: 0, total: 3 });
assert.equal(isFinished(s), false);

// Отмена: возвращает локальные решения и позицию
const undone = popUndo(s);
assert.equal(undone.bookId, "A");
assert.equal(s.books[0].edits[2].flow, "pending");
assert.equal(current(s).edit.id, "a4");
assert.equal(undone.serverPrev, null);
applyFlow(s, "A", ["a4"], "skipped", null);

// Решение по последней правке завершает поток; skipped не считаются нерешёнными
applyFlow(s, "B", ["b1"], "accepted", { b1: "pending" });
assert.equal(gotoNextPending(s), false);
assert.equal(isFinished(s), true);
assert.deepEqual(totals(s), { accepted: 2, rejected: 1, skipped: 1, pending: 0, total: 4 });
assert.equal(s.undo.at(-1).serverPrev.b1, "pending");

// Возврат пропущенных
assert.equal(requeueSkipped(s), 1);
assert.equal(current(s).edit.id, "a4");
assert.equal(isFinished(s), false);
assert.deepEqual(pendingIds(s.books[0]), ["a4"]);

// Лента книг
const rail = railItems(s);
assert.deepEqual(rail.map((r) => [r.id, r.left, r.done, r.active]), [["A", 1, false, true], ["B", 0, true, false]]);

// Пустой поток
assert.equal(isFinished(createSession([])), true);
assert.equal(current(createSession([])).edit, null);
// Прогрессивная загрузка: книги без правок ждут, затем подставляются
const lazy = createSession([
  { item: { id: "L1", title: "Л1", pending_review_count: 2 }, edits: null },
  { item: { id: "L2", title: "Л2", pending_review_count: 1 }, edits: null },
  { item: { id: "L3", title: "Л3", pending_review_count: 1 }, edits: null },
]);
assert.equal(current(lazy).edit, null);
assert.equal(isFinished(lazy), false);
assert.deepEqual(totals(lazy), { accepted: 0, rejected: 0, skipped: 0, pending: 4, total: 4 });
assert.equal(gotoNextPending(lazy), false);
assert.equal(gotoBook(lazy, 0), false);
assert.deepEqual(railItems(lazy).map((r) => [r.left, r.loading, r.done]), [[2, true, false], [1, true, false], [1, true, false]]);
fillBook(lazy, "L1", [e("l1a"), e("l1b")]);
assert.equal(loadedCount(lazy), 1);
assert.equal(current(lazy).edit.id, "l1a");
assert.deepEqual(position(lazy), { index: 1, total: 4 });
dropBook(lazy, "L2");
assert.equal(lazy.books.length, 2);
fillBook(lazy, "L3", [e("l3a", { decision: "accepted" })]); // пусто после фильтра: книга убирается
assert.equal(lazy.books.length, 1);
applyFlow(lazy, "L1", ["l1a", "l1b"], "accepted", {});
assert.equal(isFinished(lazy), true);
console.log("review_flow ok");
