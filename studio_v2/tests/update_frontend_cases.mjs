import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const frontend = path.resolve(here, "../frontend");
const updater = fs.readFileSync(path.join(frontend, "js/updater.js"), "utf8");
const html = fs.readFileSync(path.join(frontend, "index.html"), "utf8");
const css = fs.readFileSync(path.join(frontend, "css/library-settings.css"), "utf8");

function block(source, start, end) {
  const from = source.indexOf(start);
  assert.ok(from >= 0, `missing block: ${start}`);
  const to = source.indexOf(end, from + start.length);
  assert.ok(to > from, `missing block end for: ${start}`);
  return source.slice(from, to);
}

// Закрытие окна обновления никогда не отменяет фоновую загрузку.
const closeBlock = block(updater, "export function closeUpdateModal", "function maybeAutoOpenUpdate");
assert.ok(!closeBlock.includes("cancel_update_download"), "closeUpdateModal must not cancel download");
assert.ok(!closeBlock.includes("updateBusy("), "closeUpdateModal must be allowed while busy");

// «Позже»/«Свернуть в фон» только скрывает окно и запоминает пропуск для текущей сессии.
const initBlock = updater.slice(updater.indexOf("export function initUpdateUi"));
const laterBlock = block(initBlock, 'const laterBtn = $("btn-update-later")', 'const cancelBtn = $("btn-update-cancel-download")');
assert.ok(!laterBlock.includes("cancel_update_download"), "Later/background button must not cancel download");
assert.ok(laterBlock.includes("dismissedUpdateTag"), "Later must remember dismissed update tag");
assert.ok(laterBlock.includes("closeUpdateModal(false)"));

// Отмена выполняется только явной отдельной кнопкой.
const cancelBlock = block(initBlock, 'const cancelBtn = $("btn-update-cancel-download")', 'const primary = $("btn-update-primary")');
assert.ok(cancelBlock.includes("cancel_update_download"), "explicit cancel button must call cancel API");

// Автопоказ и ручная проверка.
assert.ok(updater.includes("function maybeAutoOpenUpdate"));
assert.ok(updater.includes("autoPromptedTag"));
assert.ok(updater.includes("readyPromptedTag"));
assert.ok(updater.includes("phase === \"ready\" && i.ready_to_install"));
assert.ok(updater.includes("if (res && res.update_available && res.latest_version)"));
assert.ok(updater.includes("openUpdateModal(null, { manual: true })"));
assert.ok(updater.includes("closeSettingsBeforeUpdate"));

// Капсула прогресса и готовность.
assert.ok(updater.includes("Обновление · ${pct}%"));
assert.ok(updater.includes("Установить v${tag"));
assert.ok(updater.includes("is-progress"));
assert.ok(updater.includes("is-ready"));
assert.ok(css.includes(".update-badge-btn.is-progress::after"));
assert.ok(css.includes(".update-badge-btn.is-ready"));

// Пустой changelog не оставляет пустую рамку; ссылка релиза вынесена наружу.
assert.ok(updater.includes("if (card) card.classList.add(\"hidden\")"));
assert.ok(!html.includes('class="update-safe"'));
assert.ok(html.includes('id="btn-update-cancel-download"'));
assert.ok(html.includes('id="btn-update-release-page"'));
assert.ok(html.indexOf('id="btn-update-release-page"') > html.indexOf('id="update-notes-card"'));
assert.ok(!updater.includes("innerHTML"));
assert.ok(!updater.includes("insertAdjacentHTML"));

console.log("update_frontend: ok");
