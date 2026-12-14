import assert from "node:assert/strict";
import { formatShortModelName } from "../frontend/js/utils.js";

assert.equal(formatShortModelName(""), "Подключено");
assert.equal(formatShortModelName("qwen/qwen3-8b"), "qwen3 8b");
assert.equal(formatShortModelName("openai/gpt-4o-mini"), "gpt-4o-mini");

const ds1214 = formatShortModelName("deepseek/deepseek-v4.1-flash-1214");
assert.equal(ds1214, "deepseek-v4.1-flash-1214");
assert.ok(ds1214.endsWith("1214"), `суффикс 1214 потерян: ${ds1214}`);

const ds1017 = formatShortModelName("deepseek/deepseek-v4.1-flash-1017");
assert.equal(ds1017, "deepseek-v4.1-flash-1017");
assert.ok(ds1017.endsWith("1017"), `суффикс 1017 потерян: ${ds1017}`);

const longName = formatShortModelName("vendor/very-long-model-name-and-more-1214");
assert.ok(longName.endsWith("1214"), `суффикс длинного имени потерян: ${longName}`);
assert.ok(longName.includes("…"), `ожидалось многоточие: ${longName}`);
assert.ok(longName.length <= 28, `имя слишком длинное: ${longName}`);

console.log("v25_frontend: ok");
