/* Модуль recovery.js — итоги восстановления после сбоя (этап 18 плана 2.16).
   Окно «Нужно решение» показывается только если после обрыва файл книги оказался изменён вне
   приложения: ничего не удалено, пользователь явно выбирает «Оставить файл на диске» или
   «Взять сохранённую версию». Без конфликтов интерфейс ничего не показывает (кроме короткой плашки). */
"use strict";

import { $ } from "./state.js";
import { api } from "./api.js";
import { escapeHtml } from "./utils.js";
import { t } from "./i18n.js";

const POLL_MS = 1000;
const POLL_MAX = 30;

const view = { hooks: { toast: () => {}, onLibrary: () => {} }, conflicts: [], tries: 0 };

function rowHtml(c) {
  const title = c.title || c.entry_id || c.op_id;
  const id = escapeHtml(c.op_id);
  return `<li class="recovery-item" data-op="${id}">`
    + `<span class="recovery-item-title">${escapeHtml(title)}</span>`
    + `<div class="recovery-item-actions">`
    + `<button class="btn btn-secondary btn-xs" type="button" data-op="${id}" data-choice="keep_disk">${escapeHtml(t("recovery.keepDisk"))}</button>`
    + `<button class="btn btn-ghost btn-xs" type="button" data-op="${id}" data-choice="use_saved">${escapeHtml(t("recovery.useSaved"))}</button>`
    + `</div>`
    + `<p class="recovery-item-hint">${escapeHtml(t("recovery.keepDiskHint"))}</p>`
    + `<p class="recovery-item-hint">${escapeHtml(t("recovery.useSavedHint"))}</p>`
    + `</li>`;
}

function render() {
  const list = $("recovery-list");
  if (list) list.innerHTML = view.conflicts.map(rowHtml).join("");
}

export function closeRecoveryModal() {
  const m = $("modal-recovery");
  if (m) m.classList.add("hidden");
}

export function openRecoveryModal(conflicts) {
  view.conflicts = Array.isArray(conflicts) ? conflicts : [];
  if (!view.conflicts.length) return;
  render();
  const m = $("modal-recovery");
  if (m) m.classList.remove("hidden");
}

async function resolve(opId, choice) {
  if (!api() || !api().resolve_recovery_conflict) return;
  const res = await api().resolve_recovery_conflict(opId, choice);
  if (!res || !res.ok) {
    view.hooks.toast((res && res.message) || t("recovery.failed"), "error");
    return;
  }
  view.conflicts = Array.isArray(res.conflicts) ? res.conflicts : view.conflicts.filter((c) => c.op_id !== opId);
  if (Array.isArray(res.library)) view.hooks.onLibrary(res.library);
  view.hooks.toast(t("recovery.resolved"), "success");
  if (view.conflicts.length) render();
  else closeRecoveryModal();
}

async function pollStatus() {
  if (!api() || !api().get_recovery_status) return;
  let st = null;
  try {
    st = await api().get_recovery_status();
  } catch (_e) {
    st = null;
  }
  if (!st || !st.ok) return;
  if (!st.ready) {
    view.tries += 1;
    if (view.tries < POLL_MAX) setTimeout(pollStatus, POLL_MS);
    return;
  }
  const rep = st.report || {};
  const restored = Number(rep.recovered || 0) + Number(rep.rolled_back || 0);
  if (restored > 0) view.hooks.toast(t("recovery.notice", { count: restored }), "info");
  if (Number(st.conflicts || 0) > 0) {
    const res = await api().get_recovery_conflicts();
    if (res && res.ok) openRecoveryModal(res.conflicts);
  }
}

export function initRecoveryUi(hooks) {
  view.hooks = { ...view.hooks, ...(hooks || {}) };
  const list = $("recovery-list");
  if (list) {
    list.addEventListener("click", (e) => {
      const btn = e.target && e.target.closest ? e.target.closest("button[data-choice]") : null;
      if (btn) resolve(btn.dataset.op, btn.dataset.choice);
    });
  }
  if ($("btn-close-recovery")) $("btn-close-recovery").addEventListener("click", closeRecoveryModal);
  if ($("btn-recovery-ok")) $("btn-recovery-ok").addEventListener("click", closeRecoveryModal);
  setTimeout(pollStatus, 600);
}
