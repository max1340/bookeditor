import assert from "node:assert/strict";
import { formatLibDate, normalizeDateMs } from "../frontend/js/utils.js";

const localNoon = new Date(2024, 0, 1, 12, 0, 0);
const ms = localNoon.getTime();
const seconds = Math.floor(ms / 1000);

assert.equal(normalizeDateMs(seconds), ms, "секунды должны стать миллисекундами");
assert.equal(normalizeDateMs(ms), ms, "миллисекунды не должны меняться");
assert.equal(normalizeDateMs(String(seconds)), ms, "числовая строка в секундах");
assert.equal(normalizeDateMs("2024-01-01T12:00:00"), ms, "локальная ISO-строка");
assert.equal(normalizeDateMs("not-a-date"), null, "мусор должен отбрасываться");
assert.equal(normalizeDateMs(0), null, "нулевое время не должно давать 1970 год");

assert.equal(formatLibDate(ms), "01.01.2024", "миллисекунды");
assert.equal(formatLibDate(seconds), "01.01.2024", "секунды не превращаются в 1970");
assert.equal(formatLibDate("2024-01-01T12:00:00"), "01.01.2024", "ISO-строка");
assert.equal(formatLibDate(0), "", "нулевое время скрывается");
assert.equal(formatLibDate("not-a-date"), "", "мусор скрывается");

console.log("ux_polish: ok");
