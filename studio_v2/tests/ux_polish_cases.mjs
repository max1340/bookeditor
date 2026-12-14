import assert from "node:assert/strict";
import { formatLibDate, formatRateNumber, normalizeAuthorDisplay, normalizeDateMs } from "../frontend/js/utils.js";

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

assert.equal(formatRateNumber(0.1), "0.10", "цена 0.10 имеет два знака");
assert.equal(formatRateNumber(0.5), "0.50", "цена 0.50 имеет два знака");
assert.equal(formatRateNumber(0.026), "0.026", "малые цены сохраняют три знака");
assert.equal(formatRateNumber(0.26), "0.26", "цена 0.26");
assert.equal(formatRateNumber(0.004), "0.004", "очень малая цена");

assert.equal(normalizeAuthorDisplay(""), "Без автора", "пустой автор");
assert.equal(normalizeAuthorDisplay("   "), "Без автора", "пробелы вместо автора");
for (const placeholder of ["Unknown", "UNKNOWN", "неизвестен", "Неизвестно", "Неизвестный автор", "n/a", "N/A", "none", "None", "-"]) {
  assert.equal(normalizeAuthorDisplay(placeholder), "Без автора", `placeholder: ${placeholder}`);
}
assert.equal(normalizeAuthorDisplay("  Иван Иванов  "), "Иван Иванов", "реальный автор обрезается по краям");
assert.equal(normalizeAuthorDisplay("Лев Толстой"), "Лев Толстой", "реальный автор сохраняется");

console.log("ux_polish: ok");
