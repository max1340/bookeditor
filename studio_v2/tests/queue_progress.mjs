import assert from "node:assert/strict";
import {
  bookPhase, bookPct, groupQueueItems, DEFAULT_COLLAPSED_GROUPS, estimateRunEta, isRateLimitDetail, monotonicPct, queueGroup, runSummary, sortQueueItems,
} from "../frontend/js/queueprogress.js";

const mk = (id, extra) => ({ id, status: "pending", ...extra });
const queue = [
  mk("done1", { status: "done" }),
  mk("q1"),
  mk("err", { status: "error" }),
  mk("run", { status: "running", item_pct: 13, in_current_run: true }),
  mk("rev", { status: "done", pending_review_count: 2 }),
  mk("part", { status: "done", ai_outcome: { can_retry_ai: true } }),
  mk("q2"),
  mk("stop", { status: "stopped", checkpoint_pct: 40 }),
  mk("rev2", { status: "done", pending_review_count: 1 }),
];

// Порядок: проверить → в работе → ошибки/частично/остановлено → в очереди → готово; внутри группы — как добавлено.
assert.deepEqual(
  sortQueueItems(queue, "auto").map((x) => x.id),
  ["rev", "rev2", "run", "err", "part", "stop", "q1", "q2", "done1"],
);
assert.deepEqual(sortQueueItems(queue, "added").map((x) => x.id), queue.map((x) => x.id));
assert.notEqual(sortQueueItems(queue, "added"), queue, "возвращается копия");
const drafts = [
  mk("saved", { status: "done", finalized: true }),
  mk("draft", { status: "done", finalized: false }),
  mk("changed", { status: "done", finalized: true, unsaved: true }),
];
assert.ok(queueGroup(drafts[1]) < queueGroup(drafts[0]));
assert.deepEqual(groupQueueItems(sortQueueItems(drafts)).map(g => [g.key, g.items.map(i => i.id)]),
  [["draft", ["draft", "changed"]], ["done", ["saved"]]]);

// Повторная сортировка стабильна; книга перепрыгивает при смене статуса.
const once = sortQueueItems(queue).map((x) => x.id);
assert.deepEqual(sortQueueItems(sortQueueItems(queue)).map((x) => x.id), once);
const flipped = queue.map((x) => (x.id === "q2" ? { ...x, status: "done", pending_review_count: 3 } : x));
assert.deepEqual(sortQueueItems(flipped).slice(0, 3).map((x) => x.id), ["rev", "q2", "rev2"]); // внутри группы — порядок добавления

// Группы: только непустые, в порядке показа.
const grouped = groupQueueItems(sortQueueItems(queue));
assert.deepEqual(grouped.map((g) => [g.key, g.items.length]), [["review", 2], ["active", 1], ["attention", 3], ["queued", 2], ["done", 1]]);
assert.deepEqual(groupQueueItems([mk("x", { status: "done" })]).map((g) => g.key), ["done"]);
assert.deepEqual(groupQueueItems([]), []);
assert.deepEqual(DEFAULT_COLLAPSED_GROUPS, ["done"]);

// Фазы.
assert.equal(bookPhase(mk("a", { status: "running" }), new Set(["a"])), "paused");
assert.equal(bookPhase(mk("a", { status: "running" }), new Set()), "running");
assert.equal(bookPhase(mk("a", { has_checkpoint: true })), "stopped");

// Проценты именно книги.
assert.equal(bookPct(mk("a", { status: "running", item_pct: 13, progress_pct: 99 })), 13);
assert.equal(bookPct(mk("a", { status: "done" })), 100);
assert.equal(bookPct(mk("a", { checkpoint_pct: 42.4 })), 42);

// Сводка запуска: общий процент — среднее по книгам запуска, завершённые = 100.
const runQ = [
  mk("a", { status: "done", in_current_run: true }),
  mk("b", { status: "running", item_pct: 40, in_current_run: true }),
  mk("c", { in_current_run: true }),
  mk("d", { status: "done" }), // не из запуска
];
const s = runSummary(runQ, { pausedIds: new Set(["b"]) });
assert.equal(s.total, 3);
assert.equal(s.done, 1);
assert.equal(s.pct, Math.round((100 + 40 + 0) / 3));
assert.equal(s.paused, true);
assert.deepEqual(s.rows.map((r) => r.phase), ["done", "paused", "queued"]);
assert.equal(runSummary(runQ, { serverPct: 61 }).pct, 61, "серверный run_pct приоритетнее");
assert.equal(runSummary([]).total, 0);

// Монотонность.
assert.equal(monotonicPct(34, 13), 34);
assert.equal(monotonicPct(10, 12.4), 12);

// Оценка остатка: не «уточняю…» бесконечно.
assert.equal(estimateRunEta({ elapsedSec: 5, runPct: 0 }).kind, "calc");
assert.deepEqual(estimateRunEta({ elapsedSec: 100, runPct: 50 }), { kind: "value", sec: 100, source: "client" });
assert.equal(estimateRunEta({ elapsedSec: 100, runPct: 1 }).kind, "calc");
assert.equal(estimateRunEta({ elapsedSec: 100, runPct: 50, paused: true }).kind, "paused");
assert.equal(estimateRunEta({ elapsedSec: 100, runPct: 50, serverEtaSec: 30, paused: true }).sec, 30);

// Пауза по лимиту.
assert.equal(isRateLimitDetail("Лимит запросов провайдера (HTTP 429) — пауза 15 с"), true);
assert.equal(isRateLimitDetail("Отправляю запрос…"), false);

console.log("queue_progress: ok");
