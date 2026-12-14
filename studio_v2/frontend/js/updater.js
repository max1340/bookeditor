/* Модуль updater.js — выделен из прежнего app.js без изменения поведения (no build step). */
"use strict";

import { api } from "./api.js";
import { $ } from "./state.js";
import { showToast } from "./main.js";
import { parseReleaseNotes } from "./release_notes.js";

export const updateUi = { info: {}, version: "" };

const notesView = { raw: null, latest: "", blocks: [], textLength: 0, unitCount: 0, expanded: false };
let updateTrigger = null;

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

export function openUpdateModal(trigger = null) {
  const modal = $("modal-update");
  if (!modal) return;
  updateTrigger = trigger instanceof HTMLElement ? trigger : document.activeElement;
  renderUpdateModal();
  modal.classList.remove("hidden");
  const primary = $("btn-update-primary");
  if (primary) setTimeout(() => primary.focus(), 30);
}

export function closeUpdateModal(force = false) {
  const modal = $("modal-update");
  if (!modal || modal.classList.contains("hidden")) return;
  if (!force && updateBusy(updateUi.info)) return;
  modal.classList.add("hidden");
  if (updateTrigger && updateTrigger.isConnected) {
    try { updateTrigger.focus(); } catch (_e) { /* вкладка могла смениться */ }
  }
  updateTrigger = null;
}

function notesHaveMore() {
  return notesView.textLength > 600 || notesView.unitCount > 5;
}

function appendInline(target, parts) {
  for (const part of parts || []) {
    if (!part || !part.text) continue;
    if (part.type === "strong") {
      const el = document.createElement("strong");
      el.textContent = part.text;
      target.append(el);
    } else if (part.type === "em") {
      const el = document.createElement("em");
      el.textContent = part.text;
      target.append(el);
    } else if (part.type === "code") {
      const el = document.createElement("code");
      el.textContent = part.text;
      target.append(el);
    } else if (part.type === "link" && part.url) {
      const el = document.createElement("button");
      el.type = "button";
      el.className = "update-inline-link";
      el.textContent = part.text;
      el.addEventListener("click", async () => {
        const proxy = api();
        const opener = proxy && (proxy.open_external_url || proxy.open_release_page);
        if (!opener) return;
        try {
          const res = await opener(part.url);
          if (res && res.ok === false) showToast(res.message || "Не удалось открыть ссылку", "warn");
        } catch (_e) {
          showToast("Не удалось открыть ссылку", "warn");
        }
      });
      target.append(el);
    } else {
      target.append(document.createTextNode(part.text));
    }
  }
}

function renderReleaseNotes() {
  const box = $("update-notes");
  const toggle = $("btn-update-notes-toggle");
  if (!box) return;
  box.textContent = "";
  box.classList.remove("is-collapsed");

  if (!notesView.blocks.length) {
    const empty = document.createElement("p");
    empty.className = "update-notes-empty";
    empty.textContent = "Подробности этой версии — на странице релиза.";
    box.append(empty);
    if (toggle) toggle.classList.add("hidden");
    return;
  }

  for (const block of notesView.blocks) {
    if (block.type === "heading") {
      const el = document.createElement("div");
      el.className = `update-note-heading update-note-h${Math.min(Number(block.level) || 2, 3)}`;
      el.textContent = block.text;
      box.append(el);
    } else if (block.type === "list") {
      const list = document.createElement(block.ordered ? "ol" : "ul");
      list.className = "update-note-list";
      for (const item of block.items) {
        const li = document.createElement("li");
        appendInline(li, item);
        list.append(li);
      }
      box.append(list);
    } else if (block.type === "quote") {
      const quote = document.createElement("blockquote");
      quote.className = "update-note-quote";
      appendInline(quote, block.parts);
      box.append(quote);
    } else {
      const p = document.createElement("p");
      p.className = "update-note-p";
      appendInline(p, block.parts);
      box.append(p);
    }
  }

  if (toggle) {
    const hasMore = notesHaveMore();
    if (hasMore && !notesView.expanded) box.classList.add("is-collapsed");
    toggle.classList.toggle("hidden", !hasMore);
    toggle.textContent = notesView.expanded ? "Свернуть" : "Показать все изменения";
  }
}

function formatBytes(bytes) {
  const value = Number(bytes) || 0;
  if (value <= 0) return "";
  const mb = value / (1024 * 1024);
  if (mb >= 0.1) {
    return `${mb.toLocaleString("ru-RU", { minimumFractionDigits: 1, maximumFractionDigits: 1 })} МБ`;
  }
  return `${Math.max(1, Math.round(value / 1024))} КБ`;
}

function setUpdateStep(phase) {
  const order = ["download", "verify", "install"];
  const activeIndex = phase === "preparing" ? 1 : phase === "installing" || phase === "ready" ? 2 : 0;
  order.forEach((step, index) => {
    const el = $(`update-step-${step}`);
    if (!el) return;
    el.classList.toggle("is-active", index === activeIndex);
    el.classList.toggle("is-done", index < activeIndex);
  });
}

export function renderUpdateModal() {
  const i = updateUi.info;
  const ver = $("update-versions");
  const modal = $("modal-update");
  if (!ver || !modal) return;

  const phase = updatePhase(i);
  const busy = updateBusy(i);
  const frozen = Boolean(i.is_frozen !== undefined ? i.is_frozen : updateUi.frozen);
  const hasAsset = Boolean(i.asset && i.asset.browser_download_url);
  const currentVersion = updateUi.version || i.current_version || "";
  const latestVersion = i.latest_version || "";

  const titles = {
    downloading: "Загружаем обновление",
    preparing: "Проверяем обновление",
    installing: "Устанавливаем обновление",
    ready: "Готово к установке",
    cancelling: "Отменяем загрузку",
    error: "Не удалось обновить",
  };
  $("update-title").textContent = titles[phase] || "Доступно обновление";
  if (currentVersion && latestVersion) {
    ver.textContent = `v${currentVersion} → v${latestVersion}`;
    ver.classList.remove("hidden");
  } else {
    ver.textContent = "";
    ver.classList.add("hidden");
  }

  const rawNotes = String(i.release_notes || "");
  const notesKey = String(latestVersion || "");
  if (rawNotes !== notesView.raw || notesKey !== notesView.latest) {
    const parsed = parseReleaseNotes(rawNotes);
    notesView.raw = rawNotes;
    notesView.latest = notesKey;
    notesView.blocks = parsed.blocks;
    notesView.textLength = parsed.textLength;
    notesView.unitCount = parsed.unitCount;
    notesView.expanded = false;
  }
  renderReleaseNotes();

  const releasePage = $("btn-update-release-page");
  if (releasePage) {
    const showPage = Boolean(i.release_url) && Boolean(api() && (api().open_release_page || api().open_external_url));
    releasePage.classList.toggle("hidden", !showPage);
    releasePage.onclick = showPage
      ? async () => {
          const proxy = api();
          try {
            const res = proxy.open_release_page
              ? await proxy.open_release_page(i.release_url)
              : await proxy.open_external_url(i.release_url);
            if (res && res.ok === false) showToast(res.message || "Не удалось открыть страницу релиза", "warn");
          } catch (_e) {
            showToast("Не удалось открыть страницу релиза", "warn");
          }
        }
      : null;
  }

  const msg = $("update-message");
  if (msg) {
    const isError = phase === "error";
    const readyText = phase === "ready" ? (i.message || "Файл обновления проверен и готов к установке.") : "";
    msg.textContent = isError
      ? (i.message || i.error || "Не удалось обновить приложение")
      : readyText;
    msg.classList.toggle("is-error", isError);
    msg.classList.toggle("is-ready", !isError && Boolean(readyText));
  }

  const progressWrap = $("update-progress-wrap");
  const downloading = phase === "downloading" || phase === "cancelling";
  const pct = downloading ? Math.max(0, Math.min(100, Number(i.progress_pct || 0))) : 100;
  const indeterminate = phase === "preparing" || phase === "installing";
  const showProgress = phase === "downloading" || phase === "preparing" || phase === "installing" || phase === "ready" || phase === "cancelling";
  if (progressWrap) progressWrap.classList.toggle("hidden", !showProgress);
  if (showProgress) {
    setUpdateStep(phase);
    const stageLabel = phase === "preparing" ? "Проверка SHA-256"
      : phase === "installing" ? "Тихая установка и перезапуск"
      : phase === "ready" ? "Пакет проверен"
      : phase === "cancelling" ? "Останавливаем загрузку"
      : "Загрузка обновления";
    $("update-stage-label").textContent = stageLabel;
    $("update-progress-text").textContent = `${Math.round(pct)}%`;
    $("update-progress-bar").style.width = `${pct}%`;
    $("update-progress-bar").classList.toggle("is-indeterminate", indeterminate);
    const downloaded = formatBytes(i.downloaded_bytes);
    const total = formatBytes(i.total_bytes);
    $("update-progress-bytes").textContent = phase === "cancelling"
      ? "Останавливаем загрузку…"
      : phase === "downloading"
      ? (total ? `${downloaded || "0 МБ"} из ${total}` : (downloaded ? `Скачано ${downloaded}` : "Получаем размер файла…"))
      : phase === "preparing" ? "Сверяем контрольную сумму"
      : phase === "installing" ? "Приложение закроется и откроется заново"
      : "Можно установить сейчас";
  }

  modal.querySelector(".modal-card")?.setAttribute("aria-busy", busy ? "true" : "false");

  const primary = $("btn-update-primary");
  primary.textContent = !frozen || !hasAsset ? "Открыть страницу релиза"
    : phase === "downloading" ? "Загрузка…"
    : phase === "cancelling" ? "Отмена…"
    : phase === "preparing" ? "Проверка…"
    : phase === "installing" ? "Установка…"
    : phase === "ready" || i.ready_to_install ? "Установить и перезапустить"
    : "Скачать и обновить";
  primary.disabled = busy || phase === "checking";

  const closeBtn = $("btn-close-update");
  if (closeBtn) closeBtn.disabled = busy;
  const laterBtn = $("btn-update-later");
  if (laterBtn) {
    laterBtn.textContent = phase === "downloading" ? "Отменить загрузку" : "Позже";
    laterBtn.disabled = phase === "cancelling" || phase === "preparing" || phase === "installing";
  }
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
      updateUi.info.downloading = false;
      updateUi.info.installing = false;
      mergeUpdateInfo(updateUi.info);
      showToast(res.message, "warn");
    }
    if (res && res.ok) {
      const installing = Boolean(updateUi.info.ready_to_install);
      updateUi.info.phase = installing ? "installing" : "downloading";
      updateUi.info.downloading = !installing;
      updateUi.info.installing = installing;
      updateUi.info.error = "";
      updateUi.info.message = "";
      mergeUpdateInfo(updateUi.info);
    }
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
  const badge = $("btn-update-badge");
  const settingsAction = $("btn-settings-update-action");
  if (badge) badge.addEventListener("click", () => openUpdateModal(badge));
  if (settingsAction) settingsAction.addEventListener("click", () => openUpdateModal(settingsAction));

  $("btn-close-update").addEventListener("click", () => closeUpdateModal(false));
  $("btn-update-later").addEventListener("click", async () => {
    if (updateUi.info.downloading) {
      if (api() && api().cancel_update_download) await api().cancel_update_download();
      return;
    }
    closeUpdateModal(false);
  });
  $("btn-update-primary").addEventListener("click", handleUpdatePrimaryAction);

  const notesToggle = $("btn-update-notes-toggle");
  if (notesToggle) {
    notesToggle.addEventListener("click", () => {
      notesView.expanded = !notesView.expanded;
      renderReleaseNotes();
    });
  }

  const updateModal = $("modal-update");
  if (updateModal) {
    updateModal.addEventListener("click", (e) => {
      if (e.target === updateModal) closeUpdateModal(false);
    });
  }
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!updateModal || updateModal.classList.contains("hidden")) return;
    closeUpdateModal(false);
    e.stopPropagation();
  }, true);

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
