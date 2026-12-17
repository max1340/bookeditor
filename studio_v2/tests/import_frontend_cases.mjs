import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { setLang, t } from "../frontend/js/i18n.js";

for (const key of [
  "proc.importAddFail", "imp.folderReadFail", "imp.title", "proc.importDetails",
  "imp.progressAria", "imp.scanning", "imp.scanningCount", "imp.importing", "imp.importingProgress", "imp.uploading",
  "api.err500", "api.err404", "api.err400", "api.err413", "api.offline", "api.timeout", "api.uploadTimeout",
]) {
  setLang("ru");
  const ru = t(key);
  setLang("en");
  const en = t(key);
  assert.ok(ru && en && ru !== key && en !== key && ru !== en, `missing translation for ${key}`);
}
setLang("ru");

const here = path.dirname(fileURLToPath(import.meta.url));
const frontend = path.resolve(here, "../frontend");
const main = fs.readFileSync(path.join(frontend, "js/main.js"), "utf8");
const progress = fs.readFileSync(path.join(frontend, "js/progress.js"), "utf8");

function block(source, start, end) {
  const from = source.indexOf(start);
  assert.ok(from >= 0, `missing block: ${start}`);
  const to = source.indexOf(end, from + start.length);
  assert.ok(to > from, `missing block end for: ${start}`);
  return source.slice(from, to);
}

// ---------------------------------------------------------------------------
// 1. triggerPickFiles: res.ok === false показывает тост и не падает.
// ---------------------------------------------------------------------------
const pickFilesBlock = block(
  main,
  "export async function triggerPickFiles()",
  "export async function triggerPickFolder()"
);
assert.ok(pickFilesBlock.includes("res = await api().pick_files()"), "pick_files must be awaited");
assert.ok(pickFilesBlock.includes("catch (_e)"), "pick_files must be wrapped in try/catch");
assert.ok(
  pickFilesBlock.includes('showToast(t("proc.importAddFail"), "warn")'),
  "pick_files catch must show warn toast"
);
const pickFilesErrorIdx = pickFilesBlock.indexOf("if (res.ok === false)");
assert.ok(pickFilesErrorIdx >= 0, "triggerPickFiles must handle res.ok === false");
const pickFilesErrorBranch = block(
  pickFilesBlock,
  "if (res.ok === false) {",
  "const summary = buildImportSummary(res)"
);
assert.ok(
  pickFilesErrorBranch.includes('showToast(res.message || t("proc.importAddFail"), "warn")'),
  "res.ok === false must show warn toast"
);
assert.ok(pickFilesErrorBranch.includes("return;"), "res.ok === false must return early");
assert.ok(
  pickFilesErrorBranch.includes("renderImportReport(res)"),
  "res.ok === false with issues must render import report"
);
assert.ok(
  !pickFilesErrorBranch.includes("state.queue ="),
  "res.ok === false must not touch state.queue"
);

// ---------------------------------------------------------------------------
// 2. triggerPickFolder: ошибка сервера не очищает state.queue.
// ---------------------------------------------------------------------------
const pickFolderBlock = block(
  main,
  "export async function triggerPickFolder()",
  "// Браузерный drag-and-drop"
);
const folderErrorIdx = pickFolderBlock.indexOf("if (res.ok === false)");
const folderQueueIdx = pickFolderBlock.indexOf("state.queue = res.queue || []");
assert.ok(folderErrorIdx >= 0, "triggerPickFolder must handle res.ok === false");
assert.ok(folderQueueIdx > folderErrorIdx, "state.queue assignment must come after ok===false guard");
const folderErrorBranch = block(
  pickFolderBlock,
  "if (res.ok === false) {",
  "const summary = buildImportSummary(res)"
);
assert.ok(folderErrorBranch.includes("return;"), "server error must return early");
assert.ok(
  !folderErrorBranch.includes("state.queue ="),
  "server error must not clear state.queue"
);
assert.ok(
  folderErrorBranch.includes('showToast(res.message || t("imp.folderReadFail"), "warn")'),
  "server error must show warn toast"
);
assert.ok(
  folderErrorBranch.includes("renderImportReport(res)"),
  "server error with issues must render import report"
);

// ---------------------------------------------------------------------------
// 3. queue_dropped с added=0 и issues показывает предупреждение, а не ok-тост.
// ---------------------------------------------------------------------------
const queueDroppedBlock = block(
  progress,
  'if (ev.type === "queue_dropped") {',
  '} else if (ev.type === "run_start") {'
);
assert.ok(
  queueDroppedBlock.includes("const summary = showImportReport(ev)"),
  "queue_dropped must call showImportReport"
);
assert.ok(queueDroppedBlock.includes("if (ev.ok === false)"), "queue_dropped must handle ev.ok === false");
assert.ok(
  queueDroppedBlock.includes('showToast(ev.message || tr("proc.importAddFail"), "warn")'),
  "ev.ok === false must show warn toast"
);
const addedZeroIssuesBranch = block(
  queueDroppedBlock,
  "} else if (issues.length) {",
  "} else {"
);
assert.ok(
  addedZeroIssuesBranch.includes('showToast(TERMS.importSummary(0, issues.length), "warn"'),
  "added=0 with issues must show warn toast with the unified import formula"
);
assert.ok(
  !addedZeroIssuesBranch.includes('"ok"'),
  "added=0 with issues must not show ok toast"
);
assert.ok(
  queueDroppedBlock.includes('showToast(TERMS.importSummary(added, 0), "ok")'),
  "added>0 without issues must show ok toast with the unified import formula"
);

// ---------------------------------------------------------------------------
// 4. Рендер отчёта импорта: сводка + список причин.
// ---------------------------------------------------------------------------
const renderReportBlock = block(
  main,
  "const IMPORT_GROUPS",
  "// Краткая сводка в тосте"
);
assert.ok(renderReportBlock.includes("const summary = buildImportSummary(result)"));
assert.ok(renderReportBlock.includes("if (!issues.length) return null"));
assert.ok(renderReportBlock.includes('box.id = "import-report"'));
assert.ok(renderReportBlock.includes('title.textContent = t("imp.title")'));
assert.ok(renderReportBlock.includes("importSummaryLine(summary)"));
// Обновлено (аудит F4/3.3): группы по виду, человеческий текст, технический detail в «Подробности»,
// без inline-стилей и без вывода кода причины (reason).
assert.ok(renderReportBlock.includes("for (const item of group)"));
assert.ok(renderReportBlock.includes('li.dataset.kind = importGroupKey(item)'));
assert.ok(renderReportBlock.includes("item.name || item.path"));
assert.ok(renderReportBlock.includes("item.message || importItemFallback(item.kind)"));
assert.ok(renderReportBlock.includes('t("proc.importDetails")'));
assert.ok(!renderReportBlock.includes('item.reason || String(item.kind || "error")'), "reason не выводится");
assert.ok(!renderReportBlock.includes(".style."), "нет inline-стилей");
assert.ok(renderReportBlock.includes("insertBefore(box, footer)"), "отчёт встраивается над футером сайдбара");
assert.ok(renderReportBlock.includes("document.body.appendChild(box)"));

const showReportBlock = block(
  main,
  "export function showImportReport(result)",
  "function applyImportSuccess"
);
assert.ok(showReportBlock.includes("const summary = buildImportSummary(result)"));
assert.ok(showReportBlock.includes("if (summary.issues.length) renderImportReport(result)"));
assert.ok(showReportBlock.includes("return summary"));

const collectBlock = block(main, "function collectImportIssues(result)", "function buildImportSummary");
for (const field of [
  "result.issues",
  "result.errors",
  "result.rejected_items",
  "result.skipped_items",
  "result.warnings",
]) {
  assert.ok(collectBlock.includes(field), `collectImportIssues must read ${field}`);
}
assert.ok(collectBlock.includes("new Set()"), "collectImportIssues must deduplicate");
assert.ok(collectBlock.includes("seen.has(key)"), "collectImportIssues must skip duplicates");

const summaryBlock = block(main, "function buildImportSummary(result)", "function importSummaryLine");
assert.ok(summaryBlock.includes("collectImportIssues(result)"));
assert.ok(summaryBlock.includes("return { added, skipped, rejected, errors, warnings, issues }"));

// ---------------------------------------------------------------------------
// 5. Браузерный drop вызывает upload (FormData / /api/books/upload).
// ---------------------------------------------------------------------------
const uploadDroppedBlock = block(
  main,
  "async function uploadDroppedFiles(files)",
  "export async function executeClearQueue"
);
assert.ok(uploadDroppedBlock.includes("new FormData()"), "drop upload must build FormData");
assert.ok(uploadDroppedBlock.includes('form.append("files", file)'), "drop upload must append files");
assert.ok(uploadDroppedBlock.includes('fetch("/api/books/upload"'), "drop upload must call upload endpoint");
assert.ok(uploadDroppedBlock.includes('method: "POST"'), "drop upload must use POST");
assert.ok(uploadDroppedBlock.includes("body: form"), "drop upload must send FormData body");
assert.ok(uploadDroppedBlock.includes("data.upload_issues"), "drop upload must map upload_issues");
assert.ok(uploadDroppedBlock.includes("if (data.ok === false)"), "drop upload must handle ok === false");

const dropBlock = block(main, 'document.addEventListener("drop", (e) => {', "initSplitter();");
assert.ok(dropBlock.includes("if (nativeApi()) return;"), "desktop drop must not use browser upload");
assert.ok(dropBlock.includes("e.dataTransfer && e.dataTransfer.files"), "drop must read dataTransfer.files");
assert.ok(dropBlock.includes("uploadDroppedFiles(files)"), "drop must call uploadDroppedFiles");
const nativeGuardIdx = dropBlock.indexOf("if (nativeApi()) return;");
const uploadCallIdx = dropBlock.indexOf("uploadDroppedFiles(files)");
assert.ok(
  nativeGuardIdx >= 0 && nativeGuardIdx < uploadCallIdx,
  "native guard must precede browser upload"
);

// ---------------------------------------------------------------------------
// 6. api.js runtime: requestJson ok:false при ошибке; uploadViaInput cancel/таймаут.
// ---------------------------------------------------------------------------
const { api } = await import("../frontend/js/api.js");

const realSetTimeout = globalThis.setTimeout;
const realClearTimeout = globalThis.clearTimeout;

function makeInputShim() {
  const listeners = new Map();
  const input = {
    type: "",
    multiple: false,
    style: {},
    files: [],
    webkitdirectory: false,
    accept: "",
    _removed: false,
    _clicked: false,
    _onClick: null,
    setAttribute() {},
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    remove() {
      input._removed = true;
    },
    click() {
      input._clicked = true;
      if (input._onClick) input._onClick();
    },
    _emit(type) {
      for (const fn of listeners.get(type) || []) fn({ type });
    },
  };
  return input;
}

let nextInputAction = "cancel";
let lastInput = null;
const windowListeners = new Map();

globalThis.window = {
  location: { protocol: "http:" },
  addEventListener(type, fn) {
    if (!windowListeners.has(type)) windowListeners.set(type, []);
    windowListeners.get(type).push(fn);
  },
  removeEventListener(type, fn) {
    const list = windowListeners.get(type) || [];
    const idx = list.indexOf(fn);
    if (idx >= 0) list.splice(idx, 1);
  },
  open() {},
};

globalThis.document = {
  createElement(tag) {
    if (tag === "input") {
      lastInput = makeInputShim();
      lastInput._onClick = () => {
        if (nextInputAction === "cancel") {
          lastInput._emit("cancel");
        } else if (nextInputAction === "change") {
          lastInput.files = [{ name: "book.fb2" }];
          lastInput._emit("change");
        }
      };
      return lastInput;
    }
    return {
      style: {},
      setAttribute() {},
      addEventListener() {},
      append() {},
      appendChild() {},
      remove() {},
    };
  },
  body: { appendChild() {} },
};

if (typeof globalThis.FormData === "undefined") {
  globalThis.FormData = class {
    constructor() {
      this.entries = [];
    }
    append(key, value) {
      this.entries.push([key, value]);
    }
  };
}

let fetchHandler = null;
globalThis.fetch = (url, opts) => fetchHandler(url, opts);

// 6a. requestJson: HTTP-ошибка -> ok:false + человекочитаемое сообщение.
fetchHandler = async () => ({ ok: false, status: 500, json: async () => ({}) });
let res = await api().get_system_info();
assert.equal(res.ok, false, "HTTP 500 must return ok:false");
assert.equal(res.message, t("api.err500"));
assert.equal(res.status, 500);

fetchHandler = async () => ({ ok: false, status: 404, json: async () => ({}) });
res = await api().get_system_info();
assert.equal(res.ok, false);
assert.equal(res.message, t("api.err404"));

fetchHandler = async () => ({ ok: false, status: 400, json: async () => ({}) });
res = await api().get_system_info();
assert.equal(res.ok, false);
assert.equal(res.message, t("api.err400"));
assert.ok(!/\(\d{3}\)/.test(res.message), "user-facing messages must not carry bare HTTP codes");

fetchHandler = async () => ({ ok: false, status: 413, json: async () => ({}) });
res = await api().get_system_info();
assert.equal(res.ok, false);
assert.equal(res.message, t("api.err413"));

// 6b. requestJson: сетевая ошибка -> ok:false.
fetchHandler = async () => {
  throw new Error("network down");
};
res = await api().get_system_info();
assert.equal(res.ok, false);
assert.equal(res.message, t("api.offline"));

// 6c. requestJson: таймаут -> ok:false + timeout:true.
globalThis.setTimeout = (fn, delay, ...args) =>
  realSetTimeout(fn, delay >= 1000 ? 0 : delay, ...args);
fetchHandler = (_url, opts) =>
  new Promise((_resolve, reject) => {
    const signal = opts && opts.signal;
    if (signal) signal.addEventListener("abort", () => reject(new Error("aborted")));
  });
res = await api().get_system_info();
assert.equal(res.ok, false);
assert.equal(res.timeout, true);
assert.equal(res.message, t("api.timeout"));
globalThis.setTimeout = realSetTimeout;

// 6d. uploadViaInput: отмена диалога -> cancelled-результат.
nextInputAction = "cancel";
fetchHandler = async (url) => {
  if (url === "/api/books/pick-files") {
    return { ok: true, status: 200, json: async () => ({ ok: false, cancelled: true }) };
  }
  throw new Error(`unexpected fetch: ${url}`);
};
res = await api().pick_files();
assert.equal(res.ok, true, "cancel must resolve ok:true");
assert.equal(res.cancelled, true, "cancel must set cancelled:true");
assert.equal(res.added, 0);
assert.equal(res.source, "upload");
assert.ok(lastInput && lastInput._clicked, "uploadViaInput must click hidden input");
assert.ok(lastInput._removed, "uploadViaInput must remove hidden input after cancel");

// 6e. uploadViaInput: таймаут загрузки -> ok:false + timeout:true.
nextInputAction = "change";
globalThis.setTimeout = (fn, delay, ...args) =>
  realSetTimeout(fn, delay >= 1000 ? 0 : delay, ...args);
fetchHandler = (url, opts) => {
  if (url === "/api/books/pick-files") {
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ ok: false, cancelled: true }),
    });
  }
  if (url === "/api/books/upload") {
    return new Promise((_resolve, reject) => {
      const signal = opts && opts.signal;
      if (signal) signal.addEventListener("abort", () => reject(new Error("aborted")));
    });
  }
  throw new Error(`unexpected fetch: ${url}`);
};
res = await api().pick_files();
assert.equal(res.ok, false, "upload timeout must return ok:false");
assert.equal(res.timeout, true, "upload timeout must set timeout:true");
assert.equal(res.message, t("api.uploadTimeout"));
assert.equal(res.source, "upload");
globalThis.setTimeout = realSetTimeout;
globalThis.clearTimeout = realClearTimeout;

// ---------------------------------------------------------------------------
// 7. Инкрементальный импорт и защита от двойного завершения партии.
// ---------------------------------------------------------------------------
const reviewSrc = fs.readFileSync(path.join(frontend, "js/review.js"), "utf8");
assert.ok(reviewSrc.includes("export function appendQueueItems("), "review.js must export appendQueueItems");
assert.ok(reviewSrc.includes("export function patchQueueItemMeta("), "review.js must export patchQueueItemMeta");
assert.ok(reviewSrc.includes("q-card-enter"), "review.js must animate newly added queue items");
assert.ok(reviewSrc.includes("renderQueueSkeletonHtml"), "review.js must render queue skeletons while importing");

for (const evType of ["import_start", "import_progress", "import_batch", "queue_item_meta", "import_done"]) {
  assert.ok(progress.includes(`ev.type === "${evType}"`), `progress.js must handle ${evType}`);
}
assert.ok(main.includes("export function startImportBatch("), "main.js must export startImportBatch");
assert.ok(main.includes("export function finishImportBatch("), "main.js must export finishImportBatch");
assert.ok(main.includes("state.completedImportBatches"), "main.js must deduplicate import batch completion");

console.log("import_frontend: ok");
