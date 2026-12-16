// Паритет frontend/js/model_prefs.js с app/core/providers/model_prefs.py.
// Запуск: node model_prefs_cases.mjs <fixtures.json> — файл готовит test_model_prefs.py.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  applyModelPrefs,
  prefsWithHidden,
  prefsWithPinned,
  sanitizeProviderPrefs,
  validateCustomModelId,
} from "../frontend/js/model_prefs.js";

function project(groups) {
  const row = (r) => ({
    id: r.id,
    pinned: Boolean(r.pinned),
    custom: Boolean(r.custom),
    rec_hidden: Boolean(r.rec_hidden),
  });
  return {
    pinned: groups.pinned.map(row),
    recommended: groups.recommended.map(row),
    all: groups.all.map(row),
  };
}

const fixturePath = process.argv[2];
assert.ok(fixturePath, "нужен путь к JSON с кейсами");
const data = JSON.parse(readFileSync(fixturePath, "utf-8"));

for (const [idx, c] of data.sanitize.entries()) {
  assert.deepEqual(sanitizeProviderPrefs(c.raw), c.expected, `sanitize #${idx}`);
}
for (const [idx, c] of data.apply.entries()) {
  const got = project(applyModelPrefs(c.items, c.prefs, c.query || "", Boolean(c.is_local)));
  assert.deepEqual(got, c.expected, `apply #${idx} (${c.name || ""})`);
}

// Переходы состояния
const base = { pinned: ["a"], hidden: ["b"] };
assert.deepEqual(prefsWithPinned(base, "b", true), { pinned: ["a", "b"], hidden: [] }, "закрепление снимает скрытие");
assert.deepEqual(prefsWithPinned(base, "a", false), { pinned: [], hidden: ["b"] });
assert.deepEqual(prefsWithHidden(base, "a", true), { pinned: [], hidden: ["b", "a"] }, "скрытие снимает закрепление");
assert.deepEqual(prefsWithHidden(base, "b", false), { pinned: ["a"], hidden: [] });
assert.deepEqual(base, { pinned: ["a"], hidden: ["b"] }, "исходные prefs не мутируются");

// Проверка id для «Добавить модель…»
const catalog = [{ id: "vendor/known" }];
assert.equal(validateCustomModelId("  ", catalog, {}).ok, false);
assert.deepEqual(
  [validateCustomModelId("vendor/known", catalog, {}).ok, validateCustomModelId("vendor/known", catalog, {}).level],
  [true, ""],
);
const unknown = validateCustomModelId(" vendor/new ", catalog, {});
assert.equal(unknown.ok, true, "неизвестный id разрешён");
assert.equal(unknown.level, "warn", "но с предупреждением");
assert.equal(unknown.id, "vendor/new");
assert.equal(validateCustomModelId("a", catalog, { pinned: ["a"] }).ok, false, "дубль закреплённой");
assert.equal(validateCustomModelId("x".repeat(201), catalog, {}).level, "error", "слишком длинный id");
const full = { pinned: Array.from({ length: 100 }, (_v, i) => `m${i}`) };
assert.equal(validateCustomModelId("extra", catalog, full).ok, false, "не более 100 закреплённых");

console.log("model_prefs: ok");
