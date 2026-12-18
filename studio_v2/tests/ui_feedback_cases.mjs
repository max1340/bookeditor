import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { formatPctDisplay, libraryFilters } from "../frontend/js/utils.js";
import ruLocale from "../frontend/js/locales/ru.js";

const here = dirname(fileURLToPath(import.meta.url));
// CRLF → LF: на CI (Windows, autocrlf) файлы приходят с \r\n, а проверки ищут фрагменты с \n.
const read = (rel) => readFileSync(join(here, "..", "frontend", rel), "utf8").replace(/\r\n/g, "\n");

// A7: процент берётся из того же значения, что рисует полоса, а не из устаревшего lastPct.
assert.equal(formatPctDisplay(8, 100), "8%");
assert.equal(formatPctDisplay(0, 0), "0%");
assert.equal(formatPctDisplay(null, 42), "42%");

const ready = { status: "done", file_saved: true, saved_current: true };
const draft = { status: "done", is_draft: true, saved_current: false };
const pendingDraft = { ...draft, pending_review_count: 1 };
const shelf = [ready, draft, pendingDraft, { ...ready, unsaved: true },
  { ...ready, saved_current: false }, { ...ready, is_processing: true }, { status: "stopped" }];
assert.deepEqual(shelf.filter(libraryFilters.done), [ready]);
assert.deepEqual(shelf.filter(libraryFilters.draft), [draft, pendingDraft]);
assert.deepEqual(shelf.filter(libraryFilters.review), [pendingDraft]);
assert.deepEqual(shelf.filter(libraryFilters.stopped), [shelf.at(-1)]);

// A1: экран результата различает ошибку; тост зависит от итога прогона.
const progress = read("js/progress.js");
assert.ok(progress.includes('activeQ.status === "error"'), "renderResultScreen должен учитывать status=error");
assert.ok(progress.includes('tr("res.headlineError")') && ruLocale["res.headlineError"] === "Не удалось завершить обработку");
assert.ok(progress.includes("ev.books_failed"), "run_done должен читать books_failed");
assert.ok(progress.includes('"error",\n          logsAction'), "полный провал показывается тостом error с действием");

// A3: причина неудачного подключения видна, а не только в title.
const settings = read("js/settings.js");
assert.ok(settings.includes("settings-conn-reason"));
// A5: сбой связи на preflight не маскируется под «ИИ не подключён».
assert.ok(settings.includes('typeof pf.ready === "undefined"'));

// A4: баннер потери связи подключён.
assert.ok(read("index.html").includes('id="conn-banner"'));
assert.ok(read("js/api.js").includes("setConnectionListener"));

// Тосты: четыре типа, error без автозакрытия и с role=alert.
const main = read("js/main.js");
assert.ok(main.includes('new Set(["info", "ok", "warn", "error"])'));
assert.ok(main.includes('k === "error" ? "alert" : "status"'));
assert.ok(main.includes("error: 0"));

// Тосты светлые: тёмные фоны убраны.
const modalsCss = read("css/modals.css");
assert.ok(!modalsCss.includes("#143D27") && !modalsCss.includes("#42290A"), "тёмные фоны тостов должны уйти");

// ---------------------------------------------------------------------------
// Аудит 2.2 / 3.3: единые термины, числа по-русски, без сырых кодов.
// ---------------------------------------------------------------------------
const messages = await import("../frontend/js/messages.js");
assert.equal(messages.formatNumberRu(0.1, 1), "0,1");
assert.equal(messages.formatDurationRu(0.4), "0,4 с");
assert.equal(messages.formatBytesRu(2 * 1024 * 1024), "2,0 МБ");
assert.equal(messages.formatBytesRu(0), "");
assert.equal(messages.TERMS.scenarioTypoOnlyDone, "Готово (только типографика)");
assert.equal(messages.TERMS.decisionsSummary(94, 0), "принято 94 · отклонено 0");
assert.equal(messages.TERMS.importSummary(4, 2), "Добавлено 4 · не добавлено 2");
const utils = await import("../frontend/js/utils.js");
assert.equal(utils.formatFileSize(2 * 1024 * 1024), "2,0 МБ", "formatFileSize keeps export and uses ru numbers");
assert.equal(utils.formatDurationHuman(0.4), "0,4 с", "formatDurationHuman keeps export and uses ru numbers");

const indexHtml = read("index.html");
const reviewJs = read("js/review.js");
const updaterJs = read("js/updater.js");
const apiJs = read("js/api.js");
const progressJs = read("js/progress.js");
const mainJs = read("js/main.js");
const allJs = ["main.js", "progress.js", "review.js", "settings.js", "utils.js", "updater.js", "api.js"].map((f) => read(`js/${f}`)).join("\n");
const visibleHtml = indexHtml.replace(/<!--[\s\S]*?-->/g, "");

// Термины: старые названия не должны попадать в интерфейс.
for (const banned of ["базовая очистка", "Базовая очистка", "Бекап", "Лайв-превью", "лайв-превью", "принт. ·", "откл.", "Пауза и чекпоинты"]) {
  assert.ok(!visibleHtml.includes(banned) && !allJs.includes(banned), `термин «${banned}» должен уйти из интерфейса`);
}
assert.ok(!reviewJs.includes('"Внимание"'), "журнал: тег «Замечание», а не «Внимание»");
assert.ok(reviewJs.includes('t("log.tagWarn")') && ruLocale["log.tagWarn"] === "Замечание");
assert.ok(!indexHtml.includes('id="menu-book-stats"'), "F7: статистика не дублируется в меню «⋯»");
assert.ok(!allJs.includes("Добавьте книгу через центр окна"), "пустая очередь: новая формулировка");
assert.ok(!allJs.includes("Осталось: завершается"), "ETA: «Почти готово…» вместо «завершается»");
assert.ok(progressJs.includes("TERMS.etaAlmostDone"), "ETA использует «Почти готово…»");
assert.ok(!apiJs.includes("Ошибка запроса ("), "api.js: без голого HTTP-кода в тексте");

// A2: подпись XML по XSD.
assert.ok(reviewJs.includes('t("xml.validBadge")') && ruLocale["xml.validBadge"] === "XML корректен");
assert.ok(reviewJs.includes('t("xml.invalidBadge")') && ruLocale["xml.invalidBadge"] === "Не соответствует FictionBook (XSD)");
assert.ok(reviewJs.includes("xml-valid-badge\").title"), "XSD-причина уходит в title бейджа");

// A6: пустая лента для готовой книги.
assert.ok(reviewJs.includes('t("rev.nothingToFixTitle")') && ruLocale["rev.nothingToFixTitle"].includes("нечего было исправлять"));
assert.ok(reviewJs.includes('t("rev.loading")') && ruLocale["rev.loading"].includes("Правки загружаются"));

// A8: причина ошибки первой строкой карточки; Resume вторичен при error.
assert.ok(reviewJs.includes("q-error-reason"));
assert.ok(reviewJs.includes('isError ? "is-secondary" : "is-primary"'));
assert.ok(mainJs.includes('t("proc.canResumePct", { pct })') && ruLocale["proc.canResumePct"].includes("Можно продолжить с {pct}%"), "Resume-подпись с процентом");

// Импорт: одна формула.
assert.ok(progressJs.includes("TERMS.importSummary(added, missed)"));
assert.ok(mainJs.includes('label: t("proc.importDetails")') && ruLocale["proc.importDetails"] === "Подробнее", "тост импорта с действием «Подробнее»");

// Модалка обновления (аудит 2.2): заголовок по failed_step, подробности под details.
for (const [k, title] of [["upd.errDownload", "Не удалось скачать обновление"], ["upd.errVerify", "Файл обновления не прошёл проверку"], ["upd.errInstall", "Не удалось установить обновление"]]) {
  assert.ok(updaterJs.includes(`t("${k}")`) && ruLocale[k] === title, `заголовок ошибки «${title}»`);
}
assert.ok(updaterJs.includes("getUpdateErrorTitle(failedStep)"));
assert.ok(updaterJs.includes("update-step-") && updaterJs.includes('"is-failed"'), "упавший шаг подсвечивается");
assert.ok(indexHtml.includes('id="update-detail"') && indexHtml.includes('data-i18n="upd.details"') && indexHtml.includes(">Подробности</summary>"));
assert.ok(updaterJs.includes("update-detail-text"), "сырой detail выводится под «Подробности»");

// F8/F9/A3.
assert.ok(settings.includes('#modal-settings .settings-content'), "F8: вкладка сбрасывает прокрутку");
// A3: проверяем показ причины в открытом окне и сброс устаревшего ответа.
await import("./settings_connection_cases.mjs");

// A4: при неудачной загрузке превью лента не зависает в «Правки загружаются…».
assert.ok(reviewJs.includes('t("rev.loadErrTitle")') && ruLocale["rev.loadErrTitle"] === "Не удалось загрузить правки" && reviewJs.includes("data-retry-preview"), "A4: ошибка превью с «Повторить»");
assert.ok(main.includes("retryFailedPreview()"), "A4: повтор после восстановления связи");
// Баннер «Нет связи» не дублируется тостом и не перекрывает шапку.
assert.ok(main.includes("isConnectionLost()") && /Нет связи с приложением/.test(main), "нет дубля тоста при баннере");
assert.ok(/\.conn-banner\s*\{[^}]*bottom:\s*24px/.test(read("css/modals.css")), "баннер в нижнем углу");
// Этап 2: полосы dropzone над библиотекой нет — дропзона всё окно (полноэкранный оверлей).
assert.ok(/\.workspace-hero\.has-library \.hero-dropzone[^{]*\{[^}]*display:\s*none/.test(read("css/library-settings.css")), "dropzone над библиотекой скрыта");
assert.ok(reviewJs.includes('scrollIntoView({ block: "nearest" })'), "F9: активная карточка в видимой области");

// ---------------------------------------------------------------------------
// Отчёт об импорте (аудит F4/F6, 2.4): inline-стили вынесены в CSS, коды причин не выводятся.
// ---------------------------------------------------------------------------
const reportStart = mainJs.indexOf("const IMPORT_GROUPS");
const reportEnd = mainJs.indexOf("// Краткая сводка в тосте");
assert.ok(reportStart > 0 && reportEnd > reportStart, "блок отчёта об импорте найден в main.js");
const reportSrc = mainJs.slice(reportStart, reportEnd);
assert.ok(!reportSrc.includes(".style."), "renderImportReport: нет element.style.*");
assert.ok(!/style\s*=/.test(reportSrc), "renderImportReport: нет style= строк");
assert.ok(!/Object\.assign\(\s*\w+\.style/.test(reportSrc), "renderImportReport: нет Object.assign(style)");
assert.ok(!/(textContent|innerHTML)\s*=[^;]*\.reason\b/.test(reportSrc), "renderImportReport: reason не выводится пользователю");
for (const [k, label] of [["imp.kindRejected", "Не добавлено"], ["imp.kindSkipped", "Уже есть"], ["imp.kindError", "Ошибка"], ["imp.kindWarning", "Замечание"]]) {
  assert.ok(reportSrc.includes(`t("${k}")`) && ruLocale[k] === label, `группа «${label}»`);
}
assert.ok(reportSrc.includes('"duplicate_in_library"') && reportSrc.includes('t("imp.openInLib")') && ruLocale["imp.openInLib"] === "Открыть в библиотеке", "F6: действие для дубликата");
assert.ok(reportSrc.includes("details.detail") && reportSrc.includes('t("proc.importDetails")') && ruLocale["proc.importDetails"] === "Подробнее", "technical detail только в «Подробности»");
assert.ok(!reportSrc.includes("unsupported_extension") && !reportSrc.includes("empty_file"), "коды причин не зашиты в разметку");
const modalsCssImport = modalsCss.slice(modalsCss.indexOf("/* Отчёт об импорте"));
assert.ok(modalsCssImport.includes(".import-report.is-floating") && modalsCssImport.includes(".import-report__group-label"), "стили отчёта в modals.css");
assert.ok(modalsCss.includes("перекрывает") || modalsCss.includes(".res-actions"), "позиция отчёта задокументирована комментарием");

// Экран результата после перезагрузки: используем used_ai из элемента очереди.
assert.ok(progressJs.includes("res.usedAi ?? (activeQ ? activeQ.used_ai : undefined)"), "subline: used_ai из очереди при перезагрузке");
assert.ok(progressJs.includes("usedAiKnown === false"), "неизвестно (null) → нейтральный текст");

// Одна кнопка «Всё принято»: та же стилистика btn-secondary, что и в группе.
assert.ok(reviewJs.includes('btn.classList.toggle("btn-secondary", n === 0)'), "шапка: disabled-состояние = btn-secondary");
assert.ok(indexHtml.includes('id="btn-accept-all" class="btn btn-secondary'), "шапка: исходный класс btn-secondary");
assert.ok(!read("css/library-settings.css").includes(".btn-accept-all:disabled"), "нет отдельного opacity для шапки");

// Подписи капсом через .label-caps.
assert.ok(indexHtml.includes('class="section-head label-caps"'), "section-head использует .label-caps");
assert.ok(indexHtml.includes("bstat-section-title label-caps") && indexHtml.includes("update-eyebrow label-caps"));
assert.ok(read("css/layout.css").includes(".section-head {") && !/\.section-head \{[^}]*text-transform/.test(read("css/layout.css")), "дубль uppercase снят");

// Библиотека: при непустой библиотеке dropzone-блок скрыт (зона сброса — всё окно).
const libCss = read("css/library-settings.css");
assert.ok(libCss.includes(".workspace-hero.has-library .hero-dropzone"));
assert.ok(!libCss.includes("hero-compact-line"), "полоса «Перетащите ещё книги» удалена");
// «Копия» больше не бейдж карточки: живёт в подсказке строки метаданных и в меню книги.
assert.ok(!mainJs.includes("Бекап") && !mainJs.includes(">Копия</span>"), "«Копия» убрана с карточки");
assert.ok(mainJs.includes('t("lib.menuBackupPresent")') && ruLocale["lib.menuBackupPresent"] === "Есть копия исходного файла", "«Копия» доступна в меню книги");

// Пилюля ИИ: одна система, отличается только точка.
const baseCss = read("css/base.css");
assert.ok(!/\.ai-pill\.is-idle\s*\{[^}]*opacity/.test(baseCss), "is-idle не меняет весь компонент");

// Сравнение в тексте: автор/подзаголовок тем же шрифтом книги.
const reviewCss = read("css/review.css");
assert.ok(!/\.cmp-k-sub\s*\{[^}]*font-family/.test(reviewCss), "cmp-k-sub наследует --font-book");

console.log("ui_feedback: ok");
