/* Единый словарь UI-строк и форматтеры чисел (аудит 2026-12-15, раздел 3.3).
 * Модуль без зависимостей: его можно импортировать из любого файла frontend.
 */

const RU = "ru-RU";

// Числа: десятичная запятая («0,1 с», «2,0 МБ»).
export function formatNumberRu(n, digits = 0) {
  const v = Number(n);
  if (!Number.isFinite(v)) return "";
  const d = Math.max(0, Math.min(6, Math.trunc(Number(digits) || 0)));
  return new Intl.NumberFormat(RU, { minimumFractionDigits: d, maximumFractionDigits: d }).format(v);
}

// Размер файла: «512 Б», «64 КБ», «2,0 МБ».
export function formatBytesRu(bytes) {
  const b = Number(bytes || 0);
  if (!Number.isFinite(b) || b <= 0) return "";
  if (b < 1024) return `${formatNumberRu(b)} Б`;
  if (b < 1024 * 1024) return `${formatNumberRu(Math.round(b / 1024))} КБ`;
  return `${formatNumberRu(b / (1024 * 1024), 1)} МБ`;
}

// Длительность: «0,4 с», «42 с», «3 мин 05 с», «2 ч 10 мин». Пустое значение — «—».
export function formatDurationRu(secVal) {
  const sNum = Number(secVal || 0);
  if (!Number.isFinite(sNum) || sNum <= 0) return "—";
  if (sNum < 10) return `${formatNumberRu(sNum, 1)} с`;
  const total = Math.round(sNum);
  if (total < 60) return `${total} с`;
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  if (mins < 60) return secs ? `${mins} мин ${secs} с` : `${mins} мин`;
  const hrs = Math.floor(mins / 60);
  const remM = mins % 60;
  return remM ? `${hrs} ч ${remM} мин` : `${hrs} ч`;
}

// Минус в счётчиках diff — типографский U+2212.
export const MINUS = "−";
export const ARROW = "→";

// Словарь терминов (аудит, таблица 3.3). Один источник для всех экранов фронтенда.
export const TERMS = Object.freeze({
  statusPending: "В очереди",
  statusRunning: "Обработка",
  statusStopped: "Приостановлено",
  statusDone: "Готово",
  statusReview: "Проверить",
  statusError: "Ошибка",
  scenarioTypoOnly: "Только типографика",
  scenarioTypoOnlyDone: "Готово (только типографика)",
  scenarioTypoOnlyNoAi: "Без ИИ (только типографика)",
  scenarioTypoOnlyHint: "Исправлены символы, разметка и типографика",
  logEvent: "Событие",
  logWarning: "Замечание",
  logError: "Ошибка",
  logWarningsFilter: "Замечания",
  backup: "Резервная копия",
  backupBadge: "Копия",
  checkpoint: "сохранённый прогресс",
  liveEdits: "Правки по ходу",
  beforeAfter: "Было → Стало",
  timeout: "Время ожидания",
  serverAddress: "Адрес сервера",
  importRejected: "Не добавлено",
  importSkipped: "Уже есть",
  etaAlmostDone: "Почти готово…",
  etaCalculating: "расчёт…",
  importSummary: (added, skipped) => `Добавлено ${formatNumberRu(added)} · не добавлено ${formatNumberRu(skipped)}`,
  decisionsSummary: (accepted, rejected) => `принято ${formatNumberRu(accepted)} · отклонено ${formatNumberRu(rejected)}`,
});
