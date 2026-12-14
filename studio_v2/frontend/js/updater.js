/* Модуль updater.js — выделен из прежнего app.js без изменения поведения (no build step). */
"use strict";

import { api } from "./api.js";
import { $ } from "./state.js";
import { showToast } from "./main.js";

export const updateUi = { info: {}, version: "" };

export function mergeUpdateInfo(src) {
  if (!src) return;
  Object.assign(updateUi.info, src);
  if (src.current_version) updateUi.version = src.current_version;
  renderUpdateBadge();
  renderSettingsUpdateBlock();
  renderUpdateModal();
}

export function renderUpdateBadge() {
  const b = $("btn-update-badge");
  if (!b) return;
  const i = updateUi.info;
  const show = Boolean(i.update_available && i.latest_version);
  b.classList.toggle("hidden", !show);
  if (show) b.textContent = `Доступно обновление v${i.latest_version}`;
}

export function updatePhase(i) {
  if (i.phase) return i.phase;
  if (i.installing) return "installing";
  if (i.downloading) return "downloading";
  if (i.checking) return "checking";
  if (i.ready_to_install) return "ready";
  return "idle";
}

export function updateBusy(i) {
  const phase = updatePhase(i);
  return Boolean(i.downloading || i.installing || phase === "cancelling" || phase === "preparing");
}

export function renderSettingsUpdateBlock() {
  const v = $("settings-app-version");
  const s = $("settings-update-status");
  const action = $("btn-settings-update-action");
  const settingsMessage = $("settings-update-message");
  const i = updateUi.info;
  const phase = updatePhase(i);
  const busy = updateBusy(i) || phase === "checking";
  if (v) v.textContent = updateUi.version || "—";
  if (s) {
    s.textContent = phase === "checking" ? "проверяем…"
      : phase === "downloading" ? "загружаем…"
      : phase === "preparing" ? "проверяем обновление…"
      : phase === "installing" ? "устанавливаем…"
      : i.update_available ? `доступна v${i.latest_version}`
      : i.error ? "нет связи с GitHub"
      : i.latest_version ? "у вас последняя версия" : "не проверялось";
  }
  if (action) {
    const show = Boolean(i.update_available && i.latest_version);
    action.classList.toggle("hidden", !show);
    action.textContent = phase === "downloading" ? "Загрузка…"
      : phase === "preparing" ? "Проверка…"
      : phase === "installing" ? "Установка…"
      : i.latest_version ? `Обновить до v${i.latest_version}` : "Обновить";
    action.disabled = busy;
  }
  if (settingsMessage) {
    const isError = phase === "error" || Boolean(i.error);
    settingsMessage.textContent = isError ? (i.message || i.error || "Не удалось проверить обновления") : "";
    settingsMessage.classList.toggle("is-error", isError);
  }
}

export function openUpdateModal() {
  renderUpdateModal();
  const modal = $("modal-update");
  if (modal) modal.classList.remove("hidden");
}

export function renderUpdateModal() {
  const i = updateUi.info;
  const ver = $("update-versions");
  if (!ver) return;
  ver.textContent = `v${updateUi.version || "?"} → v${i.latest_version || "?"}`;
  $("update-notes").textContent = i.release_notes || "Список изменений не указан.";
  const phase = updatePhase(i);
  const busy = updateBusy(i);
  const msg = $("update-message");
  if (msg) {
    msg.textContent = i.message || "";
    msg.classList.toggle("is-error", phase === "error" || Boolean(i.error));
  }
  const pct = Math.max(0, Math.min(100, Number(i.progress_pct || 0)));
  const showProgress = busy || phase === "ready" || phase === "error";
  $("update-progress-wrap").classList.toggle("hidden", !showProgress);
  $("update-progress-bar").style.width = `${pct}%`;
  $("update-progress-text").textContent = `${Math.round(pct)}%`;
  const primary = $("btn-update-primary");
  const closeBtn = $("btn-close-update");
  const laterBtn = $("btn-update-later");
  const frozen = Boolean(i.is_frozen !== undefined ? i.is_frozen : updateUi.frozen);
  const hasAsset = Boolean(i.asset && i.asset.browser_download_url);
  primary.textContent = !frozen || !hasAsset ? "Открыть страницу релиза"
    : phase === "downloading" ? "Загрузка…"
    : phase === "cancelling" ? "Отмена…"
    : phase === "preparing" ? "Проверка…"
    : phase === "installing" ? "Установка и перезапуск…"
    : phase === "ready" || i.ready_to_install ? "Обновить и перезапустить"
    : "Скачать и обновить";
  primary.disabled = busy || phase === "checking";
  if (closeBtn) closeBtn.disabled = Boolean(i.downloading || phase === "cancelling");
  if (laterBtn) laterBtn.textContent = i.downloading ? "Отменить загрузку" : "Позже";
}

export function handleUpdateEvent(ev) {
  mergeUpdateInfo(ev);
  if (ev.type === "update_status" && ev.phase === "cancelled") {
    showToast("Загрузка обновления отменена", "info");
    return;
  }
  if (ev.manual && ev.type === "update_status" && !ev.checking) {
    showToast(ev.update_available ? `Доступна версия v${ev.latest_version}`
      : (ev.error ? (ev.message || "Не удалось проверить обновления") : "Установлена последняя версия"), "info");
  }
}

export async function handleCheckUpdates() {
  if (!api() || !api().check_for_updates) return;
  updateUi.info.checking = true;
  updateUi.info.error = "";
  updateUi.info.message = "";
  renderSettingsUpdateBlock();
  try {
    const res = await api().check_for_updates(true);
    updateUi.info.checking = false;
    mergeUpdateInfo(res);
    if (res && res.update_available && res.latest_version) openUpdateModal();
  } catch (_e) {
    updateUi.info.checking = false;
    updateUi.info.phase = "error";
    updateUi.info.error = "Не удалось проверить обновления";
    updateUi.info.message = "Не удалось проверить обновления. Проверьте соединение и попробуйте ещё раз.";
    mergeUpdateInfo(updateUi.info);
    showToast(updateUi.info.message, "warn");
  }
}

export async function handleUpdatePrimaryAction() {
  const i = updateUi.info;
  if (updateBusy(i) || i.checking) return;
  const frozen = Boolean(i.is_frozen !== undefined ? i.is_frozen : updateUi.frozen);
  if (!frozen || !(i.asset && i.asset.browser_download_url)) {
    if (api()) api().open_release_page(i.release_url || "");
    return;
  }
  try {
    let res = null;
    if (api() && api().download_and_install_update) {
      res = await api().download_and_install_update();
    } else if (i.ready_to_install) {
      res = await api().install_update_and_restart();
    } else {
      res = await api().start_update_download();
    }
    if (res && !res.ok && res.message) {
      updateUi.info.phase = "error";
      updateUi.info.error = res.message;
      updateUi.info.message = res.message;
      mergeUpdateInfo(updateUi.info);
      showToast(res.message, "warn");
    }
    if (res && res.ok) mergeUpdateInfo(res);
  } catch (_e) {
    updateUi.info.phase = "error";
    updateUi.info.error = "Не удалось запустить обновление";
    updateUi.info.message = "Не удалось запустить обновление. Попробуйте ещё раз или откройте страницу релиза.";
    updateUi.info.downloading = false;
    updateUi.info.installing = false;
    mergeUpdateInfo(updateUi.info);
    showToast(updateUi.info.message, "warn");
  }
}

export function initUpdateUi() {
  const close = () => {
    if (updateUi.info.downloading) return;
    $("modal-update").classList.add("hidden");
  };
  $("btn-update-badge").addEventListener("click", openUpdateModal);
  const settingsAction = $("btn-settings-update-action");
  if (settingsAction) settingsAction.addEventListener("click", openUpdateModal);
  $("btn-close-update").addEventListener("click", close);
  $("btn-update-later").addEventListener("click", async () => {
    if (updateUi.info.downloading) {
      if (api() && api().cancel_update_download) await api().cancel_update_download();
      return;
    }
    close();
  });
  $("btn-update-primary").addEventListener("click", handleUpdatePrimaryAction);
  $("btn-check-updates").addEventListener("click", handleCheckUpdates);
  setTimeout(async () => {
    try {
      if (api() && api().get_update_state) {
        const st = await api().get_update_state();
        mergeUpdateInfo(st);
        if (api().get_initial_state) {
          const init = await api().get_initial_state();
          updateUi.frozen = Boolean(init && init.is_frozen);
          if (init && init.app_version) { updateUi.version = init.app_version; renderSettingsUpdateBlock(); }
        }
      }
    } catch (_e) { /* офлайн: молча */ }
  }, 1500);
}
