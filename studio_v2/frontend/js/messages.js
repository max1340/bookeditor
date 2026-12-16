/* Единый словарь UI-строк и форматтеры чисел.
 * Модуль без тяжёлых зависимостей: его можно импортировать из любого файла frontend и Node-тестов.
 */
import { getLang, t } from "./i18n.js";

function localeTag() {
  return getLang() === "en" ? "en-US" : "ru-RU";
}

// Числа: локализованный разделитель («0,1» / «0.1»).
export function formatNumber(n, digits = 0) {
  const v = Number(n);
  if (!Number.isFinite(v)) return "";
  const d = Math.max(0, Math.min(6, Math.trunc(Number(digits) || 0)));
  return new Intl.NumberFormat(localeTag(), { minimumFractionDigits: d, maximumFractionDigits: d }).format(v);
}

// Совместимый алиас для существующих импортов и тестов.
export function formatNumberRu(n, digits = 0) {
  return formatNumber(n, digits);
}

// Размер файла: «512 Б» / «512 B», «64 КБ» / «64 KB», «2,0 МБ» / «2.0 MB».
export function formatBytes(bytes) {
  const b = Number(bytes || 0);
  if (!Number.isFinite(b) || b <= 0) return "";
  const isEn = getLang() === "en";
  if (b < 1024) return `${formatNumber(b)} ${isEn ? "B" : "Б"}`;
  if (b < 1024 * 1024) return `${formatNumber(Math.round(b / 1024))} ${isEn ? "KB" : "КБ"}`;
  return `${formatNumber(b / (1024 * 1024), 1)} ${isEn ? "MB" : "МБ"}`;
}

export function formatBytesRu(bytes) {
  return formatBytes(bytes);
}

// Длительность: «0,4 с» / «0.4s», «42 с» / «42s», «3 мин 5 с» / «3m 5s». Пустое значение — «—».
export function formatDuration(secVal) {
  const sNum = Number(secVal || 0);
  if (!Number.isFinite(sNum) || sNum <= 0) return "—";
  const isEn = getLang() === "en";
  if (sNum < 10) return isEn ? `${formatNumber(sNum, 1)}s` : `${formatNumber(sNum, 1)} с`;
  const total = Math.round(sNum);
  if (total < 60) return isEn ? `${total}s` : `${total} с`;
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  if (mins < 60) {
    if (isEn) return secs ? `${mins}m ${secs}s` : `${mins}m`;
    return secs ? `${mins} мин ${secs} с` : `${mins} мин`;
  }
  const hrs = Math.floor(mins / 60);
  const remM = mins % 60;
  if (isEn) return remM ? `${hrs}h ${remM}m` : `${hrs}h`;
  return remM ? `${hrs} ч ${remM} мин` : `${hrs} ч`;
}

export function formatDurationRu(secVal) {
  return formatDuration(secVal);
}

// Минус в счётчиках diff — типографский U+2212.
export const MINUS = "−";
export const ARROW = "→";

// Словарь терминов: динамические геттеры возвращают перевод для текущего языка.
export const TERMS = Object.freeze({
  get statusPending() { return t("status.pending"); },
  get statusRunning() { return t("status.running"); },
  get statusStopped() { return t("status.stopped"); },
  get statusDone() { return t("status.done"); },
  get statusReview() { return t("status.review"); },
  get statusError() { return t("status.error"); },
  get scenarioTypoOnly() { return t("terms.scenarioTypoOnly"); },
  get scenarioTypoOnlyDone() { return t("terms.scenarioTypoOnlyDone"); },
  get scenarioTypoOnlyNoAi() { return t("terms.scenarioTypoOnlyNoAi"); },
  get scenarioTypoOnlyHint() { return t("terms.scenarioTypoOnlyHint"); },
  get logEvent() { return t("terms.logEvent"); },
  get logWarning() { return t("terms.logWarning"); },
  get logError() { return t("terms.logError"); },
  get logWarningsFilter() { return t("terms.logWarningsFilter"); },
  get backup() { return t("terms.backup"); },
  get backupBadge() { return t("terms.backupBadge"); },
  get checkpoint() { return t("terms.checkpoint"); },
  get liveEdits() { return t("terms.liveEdits"); },
  get beforeAfter() { return t("terms.beforeAfter"); },
  get timeout() { return t("terms.timeout"); },
  get serverAddress() { return t("terms.serverAddress"); },
  get importRejected() { return t("terms.importRejected"); },
  get importSkipped() { return t("terms.importSkipped"); },
  get etaAlmostDone() { return t("proc.etaAlmostDone"); },
  get etaCalculating() { return t("proc.etaCalc"); },
  importSummary: (added, skipped) => t("terms.importSummary", {
    added: formatNumber(added),
    skipped: formatNumber(skipped),
  }),
  decisionsSummary: (accepted, rejected) => t("terms.decisionsSummary", {
    accepted: formatNumber(accepted),
    rejected: formatNumber(rejected),
  }),
});
