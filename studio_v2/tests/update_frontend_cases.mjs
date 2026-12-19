import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import ruLocale from "../frontend/js/locales/ru.js";

const here = path.dirname(fileURLToPath(import.meta.url));
const frontend = path.resolve(here, "../frontend");
const updater = fs.readFileSync(path.join(frontend, "js/updater.js"), "utf8");
const api = fs.readFileSync(path.join(frontend, "js/api.js"), "utf8");
const progress = fs.readFileSync(path.join(frontend, "js/progress.js"), "utf8");
const statePy = fs.readFileSync(path.resolve(here, "../app/server/state.py"), "utf8");
const html = fs.readFileSync(path.join(frontend, "index.html"), "utf8");
const css = fs.readFileSync(path.join(frontend, "css/library-settings.css"), "utf8");
const baseCss = fs.readFileSync(path.join(frontend, "css/base.css"), "utf8");

function block(source, start, end) {
  const from = source.indexOf(start);
  assert.ok(from >= 0, `missing block: ${start}`);
  const to = source.indexOf(end, from + start.length);
  assert.ok(to > from, `missing block end for: ${start}`);
  return source.slice(from, to);
}

function cssRule(source, selector) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = source.match(new RegExp(`${escaped}\\s*\\{([^}]*)\\}`, "s"));
  assert.ok(match, `missing CSS rule: ${selector}`);
  return match[1];
}

// Закрытие окна обновления никогда не отменяет фоновую загрузку.
const closeBlock = block(updater, "export function closeUpdateModal", "function maybeAutoOpenUpdate");
assert.ok(!closeBlock.includes("cancel_update_download"), "closeUpdateModal must not cancel download");
assert.ok(!closeBlock.includes("updateBusy("), "closeUpdateModal must be allowed while busy");

// «Позже»/«Свернуть в фон» только скрывает окно и запоминает пропуск для текущей сессии.
const initBlock = updater.slice(updater.indexOf("export function initUpdateUi"));
const laterBlock = block(initBlock, 'const laterBtn = $("btn-update-later")', 'const cancelBtn = $("btn-update-cancel-download")');
assert.ok(!laterBlock.includes("cancel_update_download"), "Later/background button must not cancel download");
assert.ok(laterBlock.includes("closeUpdateModal(false)"));

// Отмена выполняется только явной отдельной кнопкой.
const cancelBlock = block(initBlock, 'const cancelBtn = $("btn-update-cancel-download")', 'const primary = $("btn-update-primary")');
assert.ok(cancelBlock.includes("cancel_update_download"), "explicit cancel button must call cancel API");

// Автопоказ и ручная проверка.
assert.ok(updater.includes("function maybeAutoOpenUpdate"));
assert.ok(!updater.includes("autoPromptedTag"), "found update must not auto-open the modal");
assert.ok(updater.includes("readyPromptedTag"));
assert.ok(updater.includes("phase === \"ready\" && i.ready_to_install"));
assert.ok(!block(updater, "export async function handleCheckUpdates", "export async function handleUpdatePrimaryAction").includes("openUpdateModal"),
  "manual check must only report status, not open the modal");
assert.ok(updater.includes("openUpdateModal(trigger, { manual: true })"), "modal opens from the Update button");
assert.ok(updater.includes("closeSettingsBeforeUpdate"));

// Капсула прогресса и готовность.
assert.ok(updater.includes('t("upd.badgeDlLabel", { pct })') && ruLocale["upd.badgeDlLabel"] === "Обновление · {pct}%");
assert.ok(updater.includes('t("upd.badgeInstallVer", { ver: tag })') && ruLocale["upd.badgeInstallVer"] === "Установить v{ver}");
assert.ok(updater.includes("is-progress"));
assert.ok(updater.includes("is-ready"));
assert.ok(css.includes(".update-badge-btn.is-progress::after"));
assert.ok(css.includes(".update-badge-btn.is-ready"));

// Капсула прогресса: полоса не выходит за скругление и не прилипает к тексту,
// длинный текст обрезается корректным ellipsis внутри сжимаемой шапки.
const badgeRule = cssRule(css, ".update-badge-btn");
assert.ok(/overflow\s*:\s*hidden/.test(badgeRule), "update badge must clip progress bar");
assert.ok(/white-space\s*:\s*nowrap/.test(badgeRule), "update badge label must stay single-line");
assert.ok(/text-overflow\s*:\s*ellipsis/.test(badgeRule), "update badge must ellipsize long label");
assert.ok(/min-width\s*:\s*0/.test(badgeRule), "update badge must be allowed to shrink");
assert.ok(/flex\s*:\s*0\s+1\s+auto/.test(badgeRule), "update badge must shrink inside topbar");
assert.ok(/max-width\s*:/.test(badgeRule), "update badge width must be bounded");
// Бейдж оформлен как соседние кнопки шапки и не использует «капсулу».
assert.ok(html.includes('class="btn btn-ghost btn-sm topbar-btn update-badge-btn hidden"'), "badge shares topbar button classes");
assert.ok(!/border-radius\s*:\s*999px/.test(badgeRule), "badge must not be a pill");
// Устаревший update_progress не меняет фазу (иначе UI залипает на «проверке»).
const evBlock = block(updater, "export function handleUpdateEvent", "export async function handleCheckUpdates");
assert.ok(evBlock.includes('ev.type === "update_progress"'), "update_progress handled separately");
// Восстановление после обрыва: update_progress снимает «повторяем», когда байты снова растут.
assert.ok(evBlock.includes('"retry_attempt"') && evBlock.includes("recoveredAt"), "progress event clears retry state");
assert.ok(updater.includes('t("upd.stageRecovered")') && ruLocale["upd.stageRecovered"] === "Связь восстановлена" && updater.includes('t("upd.speedCalc")') && ruLocale["upd.speedCalc"] === "считаем скорость…", "recovery notice and speed placeholder");
const topbarActionsRule = cssRule(baseCss, ".topbar-actions");
assert.ok(/min-width\s*:\s*0/.test(topbarActionsRule), "topbar actions must allow shrinking");
assert.ok(/flex\s*:\s*0\s+1\s+auto/.test(topbarActionsRule), "topbar actions must shrink with viewport");

// Скорость/ETA, сторож, установка при закрытии, «Что нового».
assert.ok(updater.includes("formatSpeed(i.speed_bps)") && updater.includes("formatEta(i.eta_sec)"), "speed and ETA shown while downloading");
assert.ok(updater.includes("WATCHDOG_STALL_MS") && updater.includes("get_update_state()"), "watchdog re-reads stalled state");
assert.ok(updater.includes("notifyReadyWhileAway") && updater.includes("document.hasFocus()"), "ready while away does not pop the modal");
assert.ok(html.includes('id="btn-update-on-exit"') && updater.includes("set_install_on_exit"), "install-on-exit control");
assert.ok(html.includes('id="modal-whats-new"') && updater.includes("get_whats_new") && updater.includes("ack_whats_new"), "what's new modal");

// Подпись KPI в статистике переносится на две строки, а не обрезается троеточием.
const kpiSubRule = cssRule(css, ".bstat-kpi-sub");
assert.ok(!/white-space\s*:\s*nowrap/.test(kpiSubRule), "bstat-kpi-sub must not force nowrap");
assert.ok(!/text-overflow\s*:\s*ellipsis/.test(kpiSubRule), "bstat-kpi-sub must not ellipsize");
assert.ok(/white-space\s*:\s*normal/.test(kpiSubRule), "bstat-kpi-sub must wrap");
assert.ok(/overflow-wrap\s*:\s*anywhere/.test(kpiSubRule), "bstat-kpi-sub must break long counters");
assert.ok(/line-height\s*:/.test(kpiSubRule), "bstat-kpi-sub must define readable line height");

// Числовые поля «Расширенных»: единый focus без нативного двойного outline и лишней тени.
const numberBaseMatch = css.match(/#settings-panel-advanced input\[type="number"\](?!:focus)[^{]*\{([^}]*)\}/);
assert.ok(numberBaseMatch, "advanced numeric fields must have base focus reset");
assert.ok(/outline\s*:\s*none/.test(numberBaseMatch[1]), "advanced numeric fields must remove native outline");
assert.ok(/box-shadow\s*:\s*none/.test(numberBaseMatch[1]), "advanced numeric fields must not add extra shadow");
const numberFocusMatch = css.match(/#settings-panel-advanced input\[type="number"\]:focus[^{]*\{([^}]*)\}/);
assert.ok(numberFocusMatch, "advanced numeric fields must define focus state");
assert.ok(/outline\s*:\s*none/.test(numberFocusMatch[1]), "advanced numeric focus must not draw double outline");
assert.ok(/box-shadow\s*:\s*none/.test(numberFocusMatch[1]), "advanced numeric focus must be a single border");
assert.ok(
  /border-color\s*:\s*var\(--border-strong\)/.test(numberFocusMatch[1]),
  "advanced numeric focus must use app border-strong color"
);
assert.ok(
  css.includes('#settings-panel-advanced input[type="number"]:focus-visible'),
  "advanced numeric fields must explicitly cover focus-visible"
);

// Пустой changelog не оставляет пустую рамку; ссылка релиза вынесена наружу.
assert.ok(updater.includes("if (card) card.classList.add(\"hidden\")"));
assert.ok(!html.includes('class="update-safe"'));
assert.ok(html.includes('id="btn-update-cancel-download"'));
assert.ok(html.includes('id="btn-update-release-page"'));
assert.ok(html.indexOf('id="btn-update-release-page"') > html.indexOf('id="update-notes-card"'));
assert.ok(!updater.includes("innerHTML"));
assert.ok(!updater.includes("insertAdjacentHTML"));

// Транспорт: SSE при обрыве закрывается и переключается на REST /api/events/poll.
const requestBlock = block(api, "async function requestJson", "function post(");
assert.ok(api.includes("/api/events/poll"), "REST fallback must use /api/events/poll");
assert.ok(api.includes("source.onerror"), "SSE connection must handle onerror");
const openSseBlock = block(api, "function openEventSource()", "function ensureEvents()");
assert.ok(openSseBlock.includes("new EventSource"), "SSE must be opened in openEventSource");
assert.ok(openSseBlock.includes("source.onerror"), "onerror must close and fall back");
assert.ok(openSseBlock.includes("source.close()"), "onerror must close broken EventSource");
assert.ok(openSseBlock.includes("eventsSource = null"), "onerror must reset SSE reference");
assert.ok(openSseBlock.includes("startPolling()"), "onerror must enable REST polling fallback");

// Эксклюзивность: SSE открывается только после остановки REST-polling.
assert.ok(openSseBlock.indexOf("stopPolling()") >= 0);
assert.ok(
  openSseBlock.indexOf("stopPolling()") < openSseBlock.indexOf("new EventSource"),
  "REST polling must be stopped before opening SSE"
);
const pollBlock = block(api, "function startPolling()", "function openEventSource()");
assert.ok(pollBlock.includes("if (pollTimer || eventsSource) return;"), "polling must not start alongside SSE");
assert.ok(pollBlock.includes("stopPolling()"), "fallback must be able to stop polling");
assert.ok(api.includes("if (eventsSource || pollTimer"), "ensureEvents must be idempotent");
assert.ok(api.includes("let pollTimer"), "REST polling timer state must be tracked");
assert.ok(api.includes("POLL_MAX_RUNTIME_MS"), "REST fallback must be bounded in time");
assert.ok(api.includes("POLL_INTERVAL_MS"), "REST fallback must poll with an interval");
const pollIntervalMatch = api.match(/const POLL_INTERVAL_MS\s*=\s*(\d+)/);
assert.ok(pollIntervalMatch, "POLL_INTERVAL_MS must be a numeric constant");
assert.ok(Number(pollIntervalMatch[1]) <= 300, "POLL_INTERVAL_MS must be <= 300 ms for responsive updates");
assert.ok(
  /if \(updateActive\) return 300;/.test(progress),
  "progress.js must use fast 300 ms poll rate while update is active"
);

// requestJson: bounded timeout через AbortController, сигнал опциональный для старых вызовов.
assert.ok(requestBlock.includes("AbortController"), "requestJson must use AbortController");
assert.ok(requestBlock.includes("setTimeout"), "requestJson must set a timeout");
assert.ok(requestBlock.includes("abort()"), "requestJson timeout must abort fetch");
assert.ok(requestBlock.includes("signal:"), "fetch must receive abort signal");
assert.ok(requestBlock.includes("timeoutMs"), "timeout must be configurable optional argument");

// Готовность обновления определяется статусом ready_to_install, а не progress==100.
assert.ok(updater.includes('if (phase === "ready" && i.ready_to_install)'));
assert.ok(updater.includes('const ready = phase === "ready" && Boolean(i.ready_to_install)'));
assert.ok(!/progress_pct\s*===\s*100/.test(updater), "progress_pct === 100 must not define readiness");
assert.ok(!/progress\s*===\s*100/.test(updater), "progress === 100 must not define readiness");
assert.ok(
  updater.includes('if (raw === "verification_failed") return "error";'),
  "updatePhase must map verification_failed to error"
);
assert.ok(!updater.includes("Установка отложена"), "updater must not show deferred-install banner");
assert.ok(!statePy.includes("Установка отложена"), "state.py must not emit deferred-install banner");

// Клик «Обновить» из настроек: новая логика без промежуточной модалки с повторной кнопкой.
const settingsHandlerBlock = block(
  updater,
  "export async function handleSettingsUpdateAction",
  "export function initUpdateUi"
);
assert.ok(settingsHandlerBlock.includes("closeSettingsBeforeUpdate()"), "settings action must close settings");
assert.ok(settingsHandlerBlock.includes("await handleUpdatePrimaryAction()"), "settings action must start download directly");
const idleStartIdx = settingsHandlerBlock.indexOf("await handleUpdatePrimaryAction()");
const closeSettingsIdx = settingsHandlerBlock.indexOf("closeSettingsBeforeUpdate()");
assert.ok(closeSettingsIdx >= 0 && closeSettingsIdx < idleStartIdx, "settings close before download start");
assert.ok(
  idleStartIdx < settingsHandlerBlock.indexOf("openUpdateModal(", idleStartIdx),
  "download starts before the single progress modal opens"
);
assert.ok(
  settingsHandlerBlock.includes('phase === "ready" || Boolean(i.ready_to_install)'),
  "ready_to_install opens confirmation modal"
);
assert.ok(settingsHandlerBlock.includes("updateBusy(i)"), "busy state opens existing status modal");
assert.ok(settingsHandlerBlock.includes("open_release_page"), "dev-mode/missing asset opens release page");
const settingsClickBlock = block(
  initBlock,
  'if (settingsAction) settingsAction.addEventListener("click"',
  "const closeBtn = $(\"btn-close-update\")"
);
assert.ok(
  settingsClickBlock.includes("handleSettingsUpdateAction(settingsAction)"),
  "settings button must use handleSettingsUpdateAction"
);
assert.ok(
  !settingsClickBlock.includes("openUpdateModal("),
  "settings click must not open an intermediate modal directly"
);
// При idle-состоянии в настройках нет отдельного вызова openUpdateModal без старта загрузки.
const modalAfterStartIdx = settingsHandlerBlock.indexOf("openUpdateModal(", idleStartIdx);
assert.ok(modalAfterStartIdx > idleStartIdx, "single progress modal opens only after download start");

// Кнопки модалки: downloading/preparing -> «Отменить загрузку» слева, «Свернуть в фон» справа,
// заблокированной чёрной «Загрузка…» нет.
const modalBlock = block(updater, "export function renderUpdateModal", "export function handleUpdateEvent");
assert.ok(modalBlock.includes("canBackground"), "background phase detection must exist");
assert.ok(modalBlock.includes('t("upd.btnBackground")') && ruLocale["upd.btnBackground"] === "Свернуть в фон", "background action label must exist");
assert.ok(modalBlock.includes('t("upd.cancelDownload")') && ruLocale["upd.cancelDownload"] === "Отменить загрузку", "cancel download label must exist");
assert.ok(modalBlock.includes('primary.classList.toggle("hidden", hide)'), "primary button hidden during download");
assert.ok(modalBlock.includes("else if (canBackground)"), "background phases hide primary action");
assert.ok(!modalBlock.includes('"Загрузка…"'), "no disabled black «Загрузка…» button in modal");
assert.ok(!modalBlock.includes('"Проверка…"'), "no disabled black «Проверка…» button in modal");

// «Перезапустить и установить» доступна только при ready_to_install.
assert.ok(
  /else if \(readyToInstall\)\s*\{\s*label = t\("upd\.btnRestartInstall"\);/.test(modalBlock)
    && ruLocale["upd.btnRestartInstall"] === "Перезапустить и установить",
  "install button label is gated by readyToInstall"
);
assert.ok(
  /const readyToInstall = phase === "ready" && Boolean\(i\.ready_to_install\);/.test(modalBlock),
  "readyToInstall requires phase ready and ready_to_install status"
);
const updatePhaseBlock = block(updater, "export function updatePhase", "export function updateBusy");
assert.ok(
  !/raw === "(?:downloading|preparing)"\)\s*return "ready"/.test(updatePhaseBlock),
  "downloading/preparing must never be mapped to ready"
);
assert.ok(
  !/i\.downloading\)\s*return "ready"/.test(updatePhaseBlock),
  "downloading flag must never be mapped to ready"
);
assert.ok(!/pct\s*>=\s*100/.test(modalBlock), "progress percentage must not gate install button");

// Подтверждение установки сохранено: ready открывает модалку, primary вызывает install_update_and_restart.
assert.ok(updater.includes("api().install_update_and_restart"), "install still requires explicit confirm action");
assert.ok(
  updater.includes('const isInstall = phase === "ready" && Boolean(i.ready_to_install)'),
  "primary action branches on ready_to_install"
);

// Preparing отображается как проверка файла.
assert.ok(modalBlock.includes('phase === "preparing" ? t("upd.stageVerify")') && ruLocale["upd.stageVerify"] === "Проверка файла", "preparing stage label is file check");

// Indeterminate-фазы (preparing/stopping/installing) не показывают 100%.
assert.ok(
  modalBlock.includes('indeterminate ? "…" : `${Math.round(pct)}%`'),
  "indeterminate phases must show ellipsis instead of 100%"
);

// Error-состояние показывает причину и позволяет повторить через primary-кнопку.
assert.ok(modalBlock.includes('const isError = phase === "error"'), "error phase handled");
assert.ok(modalBlock.includes('let label = t("upd.installNow")') && ruLocale["upd.installNow"] === "Обновить сейчас", "primary allows retry after error");
assert.ok(
  modalBlock.includes("error: getUpdateErrorTitle(failedStep)"),
  "error modal title must be chosen by failed_step with a neutral fallback"
);
assert.ok(
  modalBlock.includes('i.error || t("upd.errDefault")') && ruLocale["upd.errDefault"] === "Не удалось подготовить обновление",
  "error reason text is shown"
);
assert.ok(
  /isError\s*\?\s*getUpdateErrorTitle\(failedStep\)/.test(modalBlock),
  "error stage label must follow failed_step, not claim package verified"
);
assert.ok(
  /isError\s*\?\s*t\("upd\.bytesNotReady"\)/.test(modalBlock)
    && ruLocale["upd.bytesNotReady"] === "Пакет не готов к установке",
  "error progress text must not claim package ready"
);
assert.ok(
  /phase === "ready"\s*\?\s*t\("upd\.stageReady"\)/.test(modalBlock)
    && ruLocale["upd.stageReady"] === "Пакет проверен",
  "«Пакет проверен» must be shown only in ready phase"
);
assert.ok(
  /phase === "installing"\s*\?\s*t\("upd\.etaInstalling"\)\s*:\s*t\("upd\.etaReady"\)/.test(modalBlock)
    && ruLocale["upd.etaInstalling"] === "Приложение закроется и откроется заново"
    && ruLocale["upd.etaReady"] === "Можно установить сейчас",
  "«Можно установить сейчас» must be the non-error fallback only"
);
assert.ok(
  modalBlock.includes('phase === "error" ? t("upd.btnClose")')
    && ruLocale["upd.btnClose"] === "Закрыть",
  "error modal must offer «Закрыть» button"
);
assert.ok(
  modalBlock.includes('label = hasAsset ? t("upd.btnRetry") : t("upd.btnReleasePage")')
    && ruLocale["upd.btnRetry"] === "Повторить"
    && ruLocale["upd.btnReleasePage"] === "Открыть страницу релиза",
  "error modal must offer «Повторить» / release page button"
);

// Порядок кнопок модалки обновления: «Отменить загрузку» слева, «Свернуть в фон»/«Позже» правее,
// primary («Перезапустить и установить») — крайняя правая.
const cancelOrderRule = cssRule(css, ".update-foot #btn-update-cancel-download");
const laterOrderRule = cssRule(css, ".update-foot #btn-update-later");
const primaryOrderRule = cssRule(css, ".update-foot #btn-update-primary");
const orderOf = (rule, name) => {
  const m = rule.match(/order\s*:\s*(-?\d+)/);
  assert.ok(m, `${name} must define CSS order`);
  return Number(m[1]);
};
const cancelOrder = orderOf(cancelOrderRule, "cancel");
const laterOrder = orderOf(laterOrderRule, "later");
const primaryOrder = orderOf(primaryOrderRule, "primary");
assert.equal(cancelOrder, 1, "cancel download button must be first on the left");
assert.equal(laterOrder, 2, "later/background button must follow cancel");
assert.equal(primaryOrder, 3, "primary update button must be last on the right");
assert.ok(cancelOrder < laterOrder && laterOrder < primaryOrder, "button order must be cancel < later < primary");

// Во время загрузки «Свернуть в фон» становится главной тёмной кнопкой (как .btn-primary).
assert.ok(
  modalBlock.includes('laterBtn.classList.toggle("is-primary-action", canBackground)'),
  "later button must become primary action during downloading/preparing/cancelling"
);
const primaryActionRule = cssRule(css, "#btn-update-later.is-primary-action");
assert.ok(/background\s*:\s*var\(--ink\b/.test(primaryActionRule), "primary-action background must use --ink");
assert.ok(/color\s*:\s*var\(--bg-surface\b/.test(primaryActionRule), "primary-action text must use --bg-surface");
assert.ok(
  /border-color\s*:\s*var\(--ink\b/.test(primaryActionRule),
  "primary-action border must match dark background"
);
const primaryActionHoverRule = cssRule(css, "#btn-update-later.is-primary-action:hover:not(:disabled)");
assert.ok(/background\s*:\s*var\(--ink-2\b/.test(primaryActionHoverRule), "primary-action hover must use --ink-2");

console.log("update_frontend: ok");
