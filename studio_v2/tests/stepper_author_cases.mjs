import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import {
  STAGE_ORDER,
  normalizeAuthorDisplay,
  normalizeAuthorField,
  normalizeAuthorParts,
  resolveDoneStageStates,
} from "../frontend/js/utils.js";

// ---- resolveDoneStageStates ----
const rawStates = { encoding: "done", structure: "done", ocr: "skipped", save: "done" };
assert.deepEqual(
  resolveDoneStageStates({ stage_states: rawStates }),
  rawStates,
  "stage_states возвращаются как есть",
);

const fromCompleted = resolveDoneStageStates({
  completed_stages: ["encoding", "structure", "save"],
});
assert.equal(fromCompleted.encoding, "done");
assert.equal(fromCompleted.structure, "done");
assert.equal(fromCompleted.save, "done");
assert.equal(fromCompleted.ocr, "skipped");
assert.equal(fromCompleted.headings, "skipped");
assert.equal(fromCompleted.metadata, "skipped");
assert.equal(fromCompleted.proofread, "skipped");

const legacyDone = resolveDoneStageStates({ status: "done" });
for (const sid of STAGE_ORDER) {
  assert.equal(legacyDone[sid], "done", `legacy done: ${sid}`);
}

assert.equal(resolveDoneStageStates({ status: "stopped" }), null, "stopped -> null");
assert.equal(resolveDoneStageStates(null), null, "null payload -> null");

// ---- Автор ----
assert.equal(normalizeAuthorParts("Unknown", "Unknown"), "Без автора");
assert.equal(normalizeAuthorField("Unknown"), "");
assert.equal(normalizeAuthorField("Иван"), "Иван");
assert.equal(normalizeAuthorDisplay("Unknown Unknown"), "Без автора");
assert.equal(normalizeAuthorParts("Иван", "Иванов"), "Иван Иванов");

// ---- 5000+ правок: контракт review.js ----
const __dirname = path.dirname(fileURLToPath(import.meta.url));
const reviewSrc = fs.readFileSync(
  path.join(__dirname, "../frontend/js/review.js"),
  "utf8",
);

assert.ok(reviewSrc.includes("dataset.delegated"), "делегирование: dataset.delegated");
assert.ok(reviewSrc.includes("handleEditsFeedClick"), "делегирование: handleEditsFeedClick");
assert.ok(reviewSrc.includes("editsVisibleLimit"), "лимит: editsVisibleLimit");
assert.ok(
  reviewSrc.includes("filtered.slice(0, visibleLimit)"),
  "рендер ограничен visibleLimit",
);
assert.ok(
  !reviewSrc.includes('revertibleIds.join(",")'),
  "не должно быть revertibleIds.join(',') в data-gids",
);
assert.ok(!reviewSrc.includes("data-gids"), "не должно быть data-gids");
assert.ok(reviewSrc.includes("accept_edits_batch"), "быстрый путь accept_edits_batch");

const fnStart = reviewSrc.indexOf("export async function handleEditDecision");
assert.ok(fnStart >= 0, "handleEditDecision найден");
const fnEnd = reviewSrc.indexOf("\n}", fnStart);
const fnBody = reviewSrc.slice(fnStart, fnEnd);
assert.ok(
  fnBody.includes("accept_edits_batch"),
  "handleEditDecision использует accept_edits_batch",
);

console.log("stepper_author: ok");
