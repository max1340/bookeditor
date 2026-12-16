// UI overflow audit (ES module, без зависимостей).
// Как запускать:
// 1. Откройте приложение в браузерной панели при ширине 800, 1100 и 1440 px.
// 2. Вставьте тело этого файла в javascript_tool. Слово "export" перед function
//    при вставке уберите (REPL его не принимает). Импорт через import('/js/..') недоступен.
// 3. Вызовите auditOverflow() и смотрите поле violations.
// alignCheck('.btn-lib-main', '.lib-card-more', 1) проверяет вертикальное выравнивание кнопок карточек.
// В Node файл импортируется без падения: document/window трогаются только внутри функций.

const SCOPE_DEFAULT = ['.modal-backdrop:not(.hidden)', '#lib-grid'];
const FLOATING = '.usage-tooltip, .lib-menu';

function short(el) {
  let s = el.tagName.toLowerCase();
  if (el.id) s += '#' + el.id;
  if (el.classList && el.classList.length) s += '.' + [...el.classList].slice(0, 2).join('.');
  return s;
}

function isRendered(el, cs, r) {
  const visible = el.offsetParent !== null || cs.position === 'fixed';
  return visible && r.width > 0 && r.height > 0;
}

function findViolations(el) {
  const out = [];
  const cs = getComputedStyle(el);
  const r = el.getBoundingClientRect();
  const sw = el.scrollWidth;
  const cw = el.clientWidth;
  const base = {
    selector: short(el),
    text: (el.textContent || '').trim().slice(0, 40),
    scrollWidth: sw,
    clientWidth: cw,
    rect: { l: Math.round(r.left), r: Math.round(r.right), w: Math.round(r.width) },
  };
  // 1. Контент шире блока, а прокрутки нет (hidden/visible).
  if (sw > cw + 1 && !['auto', 'scroll'].includes(cs.overflowX)) {
    out.push({ kind: 'scroll-overflow', ...base });
  }
  // 2. Выход за границы родителя (плавающие tooltip/menu пропускаем).
  const parent = el.parentElement;
  if (parent && !el.closest(FLOATING) && cs.position !== 'fixed') {
    const pr = parent.getBoundingClientRect();
    if (r.left < pr.left - 1 || r.right > pr.right + 1) {
      out.push({ kind: 'outside-parent', ...base });
    }
  }
  // 3. Обрезан без многоточия.
  if (cs.overflow === 'hidden' && cs.whiteSpace === 'nowrap' && sw > cw + 1 && cs.textOverflow !== 'ellipsis') {
    out.push({ kind: 'clipped-no-ellipsis', ...base });
  }
  return out;
}

export function auditOverflow(root = document, opts = {}) {
  const selectors = opts.selectors || SCOPE_DEFAULT;
  const scopes = new Set();
  for (const sel of selectors) {
    root.querySelectorAll(sel).forEach((el) => scopes.add(el));
  }
  const checked = new Set();
  const reported = {}; // kind -> [elements], для дедупликации вложенных дубликатов
  const violations = [];
  for (const scope of scopes) {
    for (const el of scope.querySelectorAll('*')) {
      if (checked.has(el)) continue;
      checked.add(el);
      const cs = getComputedStyle(el);
      if (!isRendered(el, cs, el.getBoundingClientRect())) continue;
      for (const v of findViolations(el)) {
        const list = (reported[v.kind] = reported[v.kind] || []);
        if (list.some((anc) => anc.contains(el))) continue;
        list.push(el);
        violations.push(v);
      }
    }
  }
  return {
    width: typeof window !== 'undefined' ? window.innerWidth : null,
    count: violations.length,
    violations,
  };
}

export function alignCheck(selA = '.btn-lib-main', selB = '.lib-card-more', tol = 1) {
  const mismatches = [];
  let checked = 0;
  if (typeof document === 'undefined') return { checked, mismatches };
  document.querySelectorAll(selA).forEach((a) => {
    const box = a.closest('.lib-card-actions');
    const b = box && box.querySelector(selB);
    if (!b) return;
    checked++;
    const ra = a.getBoundingClientRect();
    const rb = b.getBoundingClientRect();
    const diff = Math.abs((ra.top + ra.bottom) / 2 - (rb.top + rb.bottom) / 2);
    if (diff > tol) {
      mismatches.push({ diff: +diff.toFixed(2), a: short(a), b: short(b), card: short(box) });
    }
  });
  return { checked, mismatches };
}

if (typeof window !== 'undefined') {
  window.auditOverflow = auditOverflow;
  window.alignCheck = alignCheck;
}
