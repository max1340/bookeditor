import assert from "node:assert/strict";
import { parseReleaseNotes } from "../frontend/js/release_notes.js";

function allText(parsed) {
  return parsed.blocks.map((block) => {
    if (block.type === "heading") return block.text;
    if (block.type === "list") {
      return block.items.map((parts) => parts.map((part) => part.text || "").join("")).join("\n");
    }
    return (block.parts || []).map((part) => part.text || "").join("");
  }).join("\n");
}

const markdown = `## FB2 Repair Studio v2.3.6

Проверочный релиз для обновления прямо из приложения.

### Что нового

- **Установщик убирает exe прошлых версий.** После обновления остаётся только \`FB2RepairStudio_v2.3.6.exe\`; файлы 2.3.3–2.3.5 удаляются.
- Остальные возможности не менялись: проверка SHA-256 и тихая установка.

### Как обновиться

1. Настройки → Расширенные → Обновления → Проверить обновления.
2. Нажать «Скачать и обновить».

### Файлы

| Файл | SHA-256 |
|---|---|
| \`FB2-Repair-Studio-Setup-v2.3.6-win64.exe\` | \`4635f109fd839504b3f5607db293eaf1c3173fdca037f38d6647a154bfe966f5\` |

**Full Changelog**: https://github.com/max1340/bookeditor/compare/v2.3.5...v2.3.6`;

const parsed = parseReleaseNotes(markdown);
const text = allText(parsed);

assert.ok(parsed.blocks.length >= 2, "должны остаться содержательные блоки");
assert.ok(parsed.unitCount >= 2, "должны остаться пункты changelog");
assert.ok(!text.includes("##"), "заголовки Markdown не должны попадать в UI");
assert.ok(!text.includes("**"), "жирный Markdown не должен попадать в UI");
assert.ok(!text.includes("`"), "обратные кавычки не должны попадать в UI");
assert.ok(!text.includes("Full Changelog"), "служебный Full Changelog не нужен в окне");
assert.ok(!text.includes("FB2-Repair-Studio-Setup"), "таблица артефактов не нужна в окне");
assert.ok(!text.includes("4635f109"), "хеши не нужны в окне");
assert.ok(!text.includes("Настройки → Расширенные"), "инструкция по установке не нужна в окне");
assert.ok(!text.includes("FB2 Repair Studio v2.3.6"), "дубль названия релиза не нужен");
assert.ok(text.includes("Установщик убирает exe прошлых версий."), "текст пункта должен сохраниться");
assert.ok(text.includes("После обновления остаётся только"), "текст после жирного фрагмента должен сохраниться с пробелом");
assert.ok(!text.includes("версий.После"), "пробел после жирного фрагмента не должен теряться");

const firstList = parsed.blocks.find((block) => block.type === "list");
assert.ok(firstList, "должен быть список");
assert.equal(firstList.items[0][0].type, "strong", "жирный фрагмент должен стать strong-частью");
assert.ok(firstList.items[0].some((part) => part.type === "code"), "код в changelog должен остаться отдельной частью");

const unsafe = parseReleaseNotes("Что нового\n\n- <script>alert(1)</script>Нормальный текст\n- [Ссылка](javascript:alert(1))");
const unsafeText = allText(unsafe);
assert.ok(!unsafeText.includes("<script"), "HTML-теги должны вырезаться");
assert.ok(!unsafeText.includes("javascript:"), "опасные ссылки не должны попадать в текст");
assert.ok(unsafeText.includes("Нормальный текст"), "обычный текст должен остаться");

const empty = parseReleaseNotes("   \n\n");
assert.equal(empty.blocks.length, 0);
assert.equal(empty.textLength, 0);

const plain = parseReleaseNotes("Простое описание релиза без Markdown.");
assert.equal(plain.blocks[0].type, "paragraph");
assert.equal(allText(plain), "Простое описание релиза без Markdown.");

const underscores = parseReleaseNotes("- Файл fb2_repair_app.py и __init__ остаются как есть.");
assert.equal(allText(underscores), "Файл fb2_repair_app.py и __init__ остаются как есть.");

console.log("release_notes: ok");
