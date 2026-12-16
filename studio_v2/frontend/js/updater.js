/* Модуль updater.js — модалка OTA, фоновая загрузка и капсула прогресса (no build step). */
"use strict";

import { api } from "./api.js";
import { $ } from "./state.js";
import { showToast } from "./main.js";
import { parseReleaseNotes } from "./release_notes.js";
import { t, getLang } from "./i18n.js";
import { formatBytes as fmtBytes, formatDuration as fmtDur } from "./messages.js";

export const updateUi = { info: {}, version: "" };

const notesView = { raw: null, latest: "", blocks: [], textLength: 0, unitCount: 0, expanded: false };
let updateTrigger = null;
let autoPromptedTag = "";
let dismissedUpdateTag = "";
let readyPromptedTag = "";
let readyNotifiedTag = "";
let floatingBadgeDismissedTag = "";
const WATCHDOG_STALL_MS = 30000;

function currentTag(info = updateUi.info) {
  return String(info.latest_version || info.tag_name || "").trim();
}

function closeSettingsBeforeUpdate() {
  const modal = $("modal-settings");
  if (modal && !modal.classList.contains("hidden")) {
    modal.classList.add("hidden");
  }
  const dd = $("set-model-dropdown");
  if (dd) dd.classList.add("hidden");
}

export function mergeUpdateInfo(src) {
  if (!src) return;
  updateUi.lastEventAt = Date.now();
  Object.assign(updateUi.info, src);
  if (src.current_version) updateUi.version = src.current_version;
  renderUpdateBadge();
  renderFloatingUpdateBadge();
  renderSettingsUpdateBlock();
  renderUpdateModal();
  maybeAutoOpenUpdate();
}

export function renderUpdateBadge() {
  const b = $("btn-update-badge");
  if (!b) return;
  const i = updateUi.info;
  const phase = updatePhase(i);
  const tag = currentTag(i);
  const busy = phase === "downloading" || phase === "preparing" || phase === "stopping" || phase === "installing";
  const ready = phase === "ready" && Boolean(i.ready_to_install);
  const isError = phase === "error";
  const show = Boolean((i.update_available && tag) || busy || ready || isError);
  b.classList.toggle("hidden", !show);
  b.classList.toggle("is-progress", busy);
  b.classList.toggle("is-ready", ready && !busy);
  b.dataset.updateState = busy ? "progress" : (isError ? "error" : (ready ? "ready" : "available"));
  const pct = Math.max(0, Math.min(100, Math.round(Number(i.progress_pct || 0))));
  b.style.setProperty("--update-pct", `${pct}%`);
  if (!show) {
    b.textContent = "";
    b.classList.remove("is-indeterminate");
    b.removeAttribute("title");
    renderFloatingUpdateBadge();
    return;
  }
  let label = "";
  let title = t("upd.openTitle");
  if (phase === "downloading") {
    label = t("upd.badgeDlLabel", { pct });
    title = t("upd.badgeDlTitle");
  } else if (phase === "preparing") {
    label = t("upd.badgeVerifyLabel");
    title = t("upd.badgeVerifyTitle");
  } else if (phase === "stopping") {
    label = t("upd.badgePauseLabel");
    title = t("upd.badgePauseTitle");
  } else if (phase === "installing") {
    label = t("upd.badgeInstLabel");
    title = t("upd.badgeInstTitle");
  } else if (isError) {
    label = t("upd.badgeErrLabel");
    title = t("upd.badgeErrTitle");
  } else if (ready) {
    label = tag ? t("upd.badgeInstallVer", { ver: tag }) : t("upd.badgeInstallGeneric");
    title = t("upd.badgeReadyTitle");
  } else {
    label = t("upd.badgeAvailVer", { ver: tag });
  }
  b.classList.toggle("is-indeterminate", busy && phase !== "downloading");
  b.textContent = "";
  const dot = document.createElement("span");
  dot.className = "ub-dot";
  dot.setAttribute("aria-hidden", "true");
  const text = document.createElement("span");
  text.className = "ub-label";
  text.textContent = label;
  b.append(dot, text);
  b.title = title;
  b.setAttribute("aria-label", title);
  renderFloatingUpdateBadge();
}

function ensureFloatingUpdateBadge() {
  let root = document.getElementById("floating-update-badge");
  if (root) return root;
  if (!document.body) return null;
  root = document.createElement("div");
  root.id = "floating-update-badge";
  root.className = "floating-update-badge hidden";
  root.setAttribute("role", "region");
  root.setAttribute("aria-label", t("upd.floatAria"));

  const mainBtn = document.createElement("button");
  mainBtn.type = "button";
  mainBtn.className = "fub-main";
  const dot = document.createElement("span");
  dot.className = "fub-dot";
  dot.setAttribute("aria-hidden", "true");
  const label = document.createElement("span");
  label.className = "fub-label";
  mainBtn.append(dot, label);
  mainBtn.addEventListener("click", () => openUpdateModal(mainBtn));

  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "fub-close";
  const svgNS = "http://www.w3.org/2000/svg";
  const closeSvg = document.createElementNS(svgNS, "svg");
  closeSvg.setAttribute("viewBox", "0 0 16 16");
  closeSvg.setAttribute("width", "12");
  closeSvg.setAttribute("height", "12");
  closeSvg.setAttribute("fill", "none");
  closeSvg.setAttribute("stroke", "currentColor");
  closeSvg.setAttribute("stroke-width", "1.75");
  closeSvg.setAttribute("stroke-linecap", "round");
  closeSvg.setAttribute("aria-hidden", "true");
  const p1 = document.createElementNS(svgNS, "path");
  p1.setAttribute("d", "M4 4l8 8M12 4l-8 8");
  closeSvg.appendChild(p1);
  closeBtn.appendChild(closeSvg);
  closeBtn.title = t("upd.floatCloseTitle");
  closeBtn.setAttribute("aria-label", t("upd.floatCloseAria"));
  closeBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    floatingBadgeDismissedTag = currentTag();
    root.classList.add("hidden");
  });

  root.append(mainBtn, closeBtn);
  document.body.appendChild(root);
  return root;
}

export function renderFloatingUpdateBadge() {
  const root = ensureFloatingUpdateBadge();
  if (!root) return;
  const i = updateUi.info;
  const phase = updatePhase(i);
  const tag = currentTag(i);
  const busy = phase === "downloading" || phase === "preparing" || phase === "stopping" || phase === "installing";
  const ready = phase === "ready" && Boolean(i.ready_to_install);
  const isError = phase === "error";
  const dismissed = Boolean(floatingBadgeDismissedTag && floatingBadgeDismissedTag === tag && !busy && !ready && !isError);
  // Пока пользователь запустил обновление (загрузка/проверка/установка), состояние показывает
  // индикатор в шапке — нижний бейдж не дублирует его.
  const show = Boolean(!busy && !dismissed && ((i.update_available && tag) || ready || isError));

  root.classList.toggle("hidden", !show);
  root.classList.toggle("is-ready", ready && !busy);
  root.dataset.updateState = busy ? "progress" : (isError ? "error" : (ready ? "ready" : "available"));
  if (!show) return;

  let text = "";
  let title = t("upd.openTitle");
  if (isError) {
    text = t("upd.floatErr");
    title = t("upd.badgeErrTitle");
  } else if (ready) {
    text = tag ? t("upd.badgeInstallVer", { ver: tag }) : t("upd.badgeInstallGeneric");
    title = t("upd.badgeReadyTitle");
  } else {
    text = t("upd.badgeAvailVer", { ver: tag });
    title = t("upd.badgeAvailTitle", { ver: tag });
  }

  const mainBtn = root.querySelector(".fub-main");
  const labelEl = root.querySelector(".fub-label");
  if (labelEl) labelEl.textContent = text;
  if (mainBtn) {
    mainBtn.title = title;
    mainBtn.setAttribute("aria-label", title);
  }
}

export function updatePhase(i) {
  const raw = String(i.phase || "");
  if (raw === "ready_to_install" || raw === "ready") return "ready";
  if (raw === "verification_failed") return "error";
  if (raw === "stopping_processing") return "stopping";
  if (raw) return raw;
  if (i.installing) return "installing";
  if (i.downloading) return "downloading";
  if (i.checking) return "checking";
  if (i.ready_to_install) return "ready";
  return "idle";
}

export function updateBusy(i) {
  const phase = updatePhase(i);
  return Boolean(
    i.downloading
    || i.installing
    || phase === "cancelling"
    || phase === "preparing"
    || phase === "stopping"
    || phase === "installing"
  );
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
    s.textContent = phase === "checking" ? t("upd.setChecking")
      : phase === "downloading" ? t("upd.setDownloading")
      : phase === "preparing" ? t("upd.setPreparing")
      : phase === "stopping" ? t("upd.setStopping")
      : phase === "installing" ? t("upd.setInstalling")
      : phase === "error" ? t("upd.setError")
      : phase === "ready" && i.ready_to_install ? t("upd.setReady")
      : i.update_available ? t("upd.setAvail", { ver: i.latest_version })
      : i.error ? t("upd.setOffline")
      : i.latest_version ? t("upd.setLatest") : t("upd.setNotChecked");
  }
  if (action) {
    const show = Boolean((i.update_available && i.latest_version) || (phase === "error" && i.latest_version));
    action.classList.toggle("hidden", !show);
    action.textContent = phase === "downloading" ? t("upd.btnLoading")
      : phase === "preparing" ? t("upd.btnChecking")
      : phase === "stopping" ? t("upd.btnStopShort")
      : phase === "installing" ? t("upd.btnInstalling")
      : phase === "error" ? t("upd.btnRetry")
      : phase === "ready" && i.ready_to_install
        ? (i.latest_version ? t("upd.badgeInstallVer", { ver: i.latest_version }) : t("upd.badgeInstallGeneric"))
      : i.latest_version ? t("upd.btnUpdateTo", { ver: i.latest_version }) : t("upd.btnUpdateGeneric");
    action.disabled = busy;
  }
  if (settingsMessage) {
    const isError = phase === "error" || Boolean(i.error);
    settingsMessage.textContent = isError ? (i.message || i.error || t("upd.errDefault")) : "";
    settingsMessage.classList.toggle("is-error", isError);
  }
}

export function openUpdateModal(trigger = null, options = {}) {
  const modal = $("modal-update");
  if (!modal) return;
  closeSettingsBeforeUpdate();
  updateTrigger = trigger instanceof HTMLElement ? trigger : document.activeElement;
  renderUpdateModal();
  modal.classList.remove("hidden");
  const primary = $("btn-update-primary");
  if (primary && !primary.disabled) setTimeout(() => primary.focus(), 30);
}

export function closeUpdateModal(force = false) {
  const modal = $("modal-update");
  if (!modal || modal.classList.contains("hidden")) return;
  // Закрытие окна никогда не отменяет фоновую загрузку или проверку SHA-256.
  modal.classList.add("hidden");
  if (updateTrigger && updateTrigger.isConnected) {
    try { updateTrigger.focus(); } catch (_e) { /* вкладка могла смениться */ }
  }
  updateTrigger = null;
}

// Окно свёрнуто или не в фокусе: не выскакиваем модалкой, а подсвечиваем бейдж и вкладку.
// Модалка откроется сама, когда пользователь вернётся в окно (см. слушатель focus).
function notifyReadyWhileAway(tag) {
  const badge = $("btn-update-badge");
  if (badge) badge.classList.add("is-attention");
  const floating = document.getElementById("floating-update-badge");
  if (floating) floating.classList.add("is-attention");
  if (!document.title.startsWith("● ")) document.title = `● ${document.title}`;
  if (readyNotifiedTag === tag) return;
  readyNotifiedTag = tag;
  showToast(t("upd.readyToast", { ver: tag }), "info");
}

function clearReadyAttention() {
  const badge = $("btn-update-badge");
  if (badge) badge.classList.remove("is-attention");
  const floating = document.getElementById("floating-update-badge");
  if (floating) floating.classList.remove("is-attention");
  if (document.title.startsWith("● ")) document.title = document.title.slice(2);
}

function maybeAutoOpenUpdate() {
  const i = updateUi.info;
  const modal = $("modal-update");
  if (!modal || !modal.classList.contains("hidden")) return;
  const tag = currentTag(i);
  if (!tag) return;
  const phase = updatePhase(i);
  if (phase === "ready" && i.ready_to_install) {
    if (readyPromptedTag !== tag) {
      if (document.hidden || !document.hasFocus()) {
        notifyReadyWhileAway(tag);
        return;
      }
      readyPromptedTag = tag;
      openUpdateModal(null, { auto: true });
    }
    return;
  }
  if (!i.update_available || phase !== "idle") return;
  if (dismissedUpdateTag === tag || autoPromptedTag === tag) return;
  autoPromptedTag = tag;
  openUpdateModal(null, { auto: true });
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
          if (res && res.ok === false) showToast(res.message || t("upd.openLinkFail"), "warn");
        } catch (_e) {
          showToast(t("upd.openLinkFail"), "warn");
        }
      });
      target.append(el);
    } else {
      target.append(document.createTextNode(part.text));
    }
  }
}

function renderNoteBlocks(box, blocks) {
  for (const block of blocks) {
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
}

function renderReleaseNotes() {
  const box = $("update-notes");
  const card = $("update-notes-card");
  const toggle = $("btn-update-notes-toggle");
  if (!box) return;
  box.textContent = "";
  box.classList.remove("is-collapsed");

  if (!notesView.blocks.length) {
    if (card) card.classList.add("hidden");
    if (toggle) toggle.classList.add("hidden");
    return;
  }
  if (card) card.classList.remove("hidden");

  renderNoteBlocks(box, notesView.blocks);

  if (toggle) {
    const hasMore = notesHaveMore();
    if (hasMore && !notesView.expanded) box.classList.add("is-collapsed");
    toggle.classList.toggle("hidden", !hasMore);
    toggle.textContent = notesView.expanded ? t("upd.hideAllChanges") : t("upd.showAllChanges");
  }
}

function formatBytes(bytes) {
  const value = Number(bytes) || 0;
  if (value <= 0) return "";
  return fmtBytes(value);
}

function formatSpeed(bps) {
  const v = Number(bps) || 0;
  if (v < 1024) return "";
  const loc = getLang() === "en" ? "en-US" : "ru-RU";
  const mb = v / (1024 * 1024);
  return mb >= 1
    ? t("upd.speedMbps", { val: mb.toLocaleString(loc, { minimumFractionDigits: 1, maximumFractionDigits: 1 }) })
    : t("upd.speedKbps", { val: Math.round(v / 1024) });
}

function formatEta(sec) {
  const s = Math.round(Number(sec) || 0);
  if (s <= 0) return "";
  return `~${fmtDur(s)}`;
}

// Заголовки фазы ошибки по шагу, на котором она случилась (failed_step: download | verify | install).
function getUpdateErrorTitle(step) {
  if (step === "download") return t("upd.errDownload");
  if (step === "verify") return t("upd.errVerify");
  if (step === "install") return t("upd.errInstall");
  return t("upd.titleError");
}
const UPDATE_STEP_ORDER = ["download", "verify", "install"];

function failedStepOf(info) {
  const step = String((info && info.failed_step) || "");
  return UPDATE_STEP_ORDER.includes(step) ? step : "";
}

function setUpdateStep(phase, failedStep = "") {
  const order = UPDATE_STEP_ORDER;
  let activeIndex = phase === "preparing" ? 1
    : phase === "stopping" || phase === "installing" || phase === "ready" ? 2
    : 0;
  if (phase === "error") {
    // Подсвечиваем шаг, на котором упало обновление; неизвестный шаг — первый.
    activeIndex = failedStep ? order.indexOf(failedStep) : 0;
    if (activeIndex < 0) activeIndex = 0;
  }
  order.forEach((step, index) => {
    const el = $(`update-step-${step}`);
    if (!el) return;
    const failed = phase === "error" && index === activeIndex;
    el.classList.toggle("is-active", index === activeIndex);
    el.classList.toggle("is-done", index < activeIndex);
    el.classList.toggle("is-failed", failed);
    if (failed) el.setAttribute("aria-current", "step");
    else el.removeAttribute("aria-current");
  });
}

export function renderUpdateModal() {
  const i = updateUi.info;
  const ver = $("update-versions");
  const modal = $("modal-update");
  if (!ver || !modal) return;

  const phase = updatePhase(i);
  const failedStep = failedStepOf(i);
  const busy = updateBusy(i);
  const frozen = Boolean(i.is_frozen !== undefined ? i.is_frozen : updateUi.frozen);
  const hasAsset = Boolean(i.asset && i.asset.browser_download_url);
  const currentVersion = updateUi.version || i.current_version || "";
  const latestVersion = i.latest_version || "";

  const titles = {
    downloading: t("upd.titleDownloading"),
    preparing: t("upd.titlePreparing"),
    stopping: t("upd.titleStopping"),
    installing: t("upd.titleInstalled"),
    ready: t("upd.titleReady"),
    cancelling: t("upd.titleCancelling"),
    error: getUpdateErrorTitle(failedStep),
  };
  $("update-title").textContent = titles[phase] || t("upd.title");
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
            if (res && res.ok === false) showToast(res.message || t("upd.openReleaseFail"), "warn");
          } catch (_e) {
            showToast(t("upd.openReleaseFail"), "warn");
          }
        }
      : null;
  }

  const msg = $("update-message");
  if (msg) {
    const isError = phase === "error";
    const isVerification = String(i.phase || "") === "verification_failed";
    let text = "";
    if (isError) {
      // Главный текст — человеческое сообщение и подсказка; сырой текст — в «Подробностях».
      // message уже содержит подсказку (message = человеческий текст + hint); hint добавляем, только если message пуст.
      text = i.message
        ? String(i.message)
        : [i.error || t("upd.errDefault"), i.hint].filter((part) => part && String(part).trim()).join(" ");
    } else if (phase === "ready" && i.install_on_exit) {
      text = t("upd.onExitMsg");
    } else if (phase === "ready") {
      text = i.processing_active
        ? t("upd.stoppingConfirm")
        : "";
    } else if (phase === "stopping") {
      text = i.message || t("upd.stoppingMsg");
    }
    msg.textContent = text;
    msg.classList.toggle("is-error", isError);
    msg.classList.toggle("is-verification", isError && isVerification);
    const warnProcessing = phase === "ready" && Boolean(i.processing_active) && !i.install_on_exit;
    msg.classList.toggle("is-ready", !isError && Boolean(text) && !warnProcessing);
    msg.classList.toggle("is-warn", warnProcessing);
  }
  const detailWrap = $("update-detail");
  if (detailWrap) {
    const rawDetail = phase === "error" ? String(i.detail || "").trim() : "";
    detailWrap.classList.toggle("hidden", !rawDetail);
    if (!rawDetail) detailWrap.open = false;
    const detailText = $("update-detail-text");
    if (detailText) detailText.textContent = rawDetail;
  }

  const progressWrap = $("update-progress-wrap");
  const downloading = phase === "downloading" || phase === "cancelling";
  const pct = downloading ? Math.max(0, Math.min(100, Number(i.progress_pct || 0))) : 100;
  const indeterminate = (phase === "downloading" && Number(i.retry_attempt) > 0) || phase === "preparing" || phase === "stopping" || phase === "installing";
  const showProgress = phase === "downloading" || phase === "preparing" || phase === "stopping"
    || phase === "installing" || phase === "ready" || phase === "cancelling" || phase === "error";
  if (progressWrap) progressWrap.classList.toggle("hidden", !showProgress);
  if (showProgress) {
    setUpdateStep(phase, failedStep);
    const isError = phase === "error";
    const retrying = phase === "downloading" && Number(i.retry_attempt) > 0;
    const stageLabel = isError ? getUpdateErrorTitle(failedStep)
      : retrying ? t("upd.stageRetrying")
      : (phase === "downloading" && updateUi.recoveredAt && Date.now() - updateUi.recoveredAt < RECOVERED_NOTICE_MS) ? t("upd.stageRecovered")
      : phase === "preparing" ? t("upd.stageVerify")
      : phase === "stopping" ? t("upd.stageStopping")
      : phase === "installing" ? t("upd.stageInstalling")
      : phase === "ready" ? t("upd.stageReady")
      : phase === "cancelling" ? t("upd.stageCancelling")
      : t("upd.stageDownload");
    $("update-stage-label").textContent = stageLabel;
    $("update-progress-text").textContent = isError ? "—" : indeterminate ? "…" : `${Math.round(pct)}%`;
    $("update-progress-bar").style.width = isError ? "0%" : `${pct}%`;
    $("update-progress-bar").classList.toggle("is-indeterminate", indeterminate && !isError);
    const downloaded = formatBytes(i.downloaded_bytes);
    const total = formatBytes(i.total_bytes);
    $("update-progress-bytes").textContent = isError
      ? t("upd.bytesNotReady")
      : phase === "cancelling"
      ? t("upd.bytesCancelling")
      : phase === "downloading" && Number(i.retry_attempt) > 0
      ? t("upd.bytesRetry", { attempt: i.retry_attempt, max: i.retry_max || 3 })
      : phase === "downloading"
      ? [
          total ? t("upd.bytesOfTotal", { dl: downloaded || "0", total }) : (downloaded ? t("upd.bytesDownloaded", { dl: downloaded }) : t("upd.bytesFetchingSize")),
          formatSpeed(i.speed_bps) || (Number(i.downloaded_bytes) > 0 ? t("upd.speedCalc") : ""),
          formatEta(i.eta_sec) ? t("upd.etaLeft", { eta: formatEta(i.eta_sec) }) : "",
        ].filter(Boolean).join(" · ")
      : phase === "preparing" ? t("upd.etaVerify")
      : phase === "stopping" ? t("upd.etaStopping")
      : phase === "installing" ? t("upd.etaInstalling")
      : t("upd.etaReady");
  }

  modal.querySelector(".modal-card")?.setAttribute("aria-busy", busy ? "true" : "false");

  // Готовность к установке определяется только серверным статусом ready_to_install,
  // а не progress==100 в фазах downloading/preparing.
  const readyToInstall = phase === "ready" && Boolean(i.ready_to_install);
  const canBackground = phase === "downloading" || phase === "preparing" || phase === "cancelling";
  const canCancel = phase === "downloading" || phase === "preparing" || phase === "cancelling";

  const primary = $("btn-update-primary");
  if (primary) {
    let label = t("upd.installNow");
    let hide = false;
    if (!frozen || !hasAsset) {
      label = t("upd.btnReleasePage");
    } else if (canBackground) {
      // В downloading/preparing главная активная кнопка — «Свернуть в фон».
      hide = true;
    } else if (phase === "stopping") {
      label = t("upd.btnStopping");
    } else if (phase === "installing") {
      label = t("upd.btnInstalling");
    } else if (phase === "error") {
      label = hasAsset ? t("upd.btnRetry") : t("upd.btnReleasePage");
    } else if (readyToInstall) {
      label = t("upd.btnRestartInstall");
    }
    primary.textContent = label;
    primary.classList.toggle("hidden", hide);
    primary.disabled = busy || phase === "checking";
  }

  const laterBtn = $("btn-update-later");
  if (laterBtn) {
    laterBtn.textContent = canBackground ? t("upd.btnBackground")
      : phase === "error" ? t("upd.btnClose")
      : t("upd.later");
    laterBtn.classList.toggle("is-primary-action", canBackground);
    laterBtn.disabled = phase === "stopping" || phase === "installing";
  }
  const onExitBtn = $("btn-update-on-exit");
  if (onExitBtn) {
    onExitBtn.classList.toggle("hidden", !readyToInstall);
    onExitBtn.textContent = i.install_on_exit ? t("upd.btnOnExitOn") : t("upd.installOnExit");
    onExitBtn.setAttribute("aria-pressed", i.install_on_exit ? "true" : "false");
  }
  const cancelBtn = $("btn-update-cancel-download");
  if (cancelBtn) {
    cancelBtn.textContent = phase === "cancelling" ? t("upd.btnCancelling") : t("upd.cancelDownload");
    cancelBtn.classList.toggle("hidden", !canCancel);
    cancelBtn.disabled = phase === "cancelling";
  }
}

// update_progress коалесцируется и может прийти ПОСЛЕ update_status «ready_to_install».
// Поэтому он обновляет только счётчики байтов, но никогда не меняет фазу и флаги готовности.
const PROGRESS_ONLY_FIELDS = ["downloaded_bytes", "total_bytes", "progress_pct"];
const RECOVERED_NOTICE_MS = 2000;

export function handleUpdateEvent(ev) {
  updateUi.lastEventAt = Date.now();
  if (ev && ev.type === "update_progress") {
    const cur = updatePhase(updateUi.info);
    if (cur === "downloading" || cur === "idle" || cur === "checking") {
      const patch = {};
      for (const key of PROGRESS_ONLY_FIELDS.concat(["speed_bps", "eta_sec", "retry_attempt", "retry_max"])) if (key in ev) patch[key] = ev[key];
      // Данные снова идут, а клиент ещё показывает «повторяем»: считаем это восстановлением связи
      // (на случай, если update_status со сбросом повтора пришёл позже или потерялся).
      if (cur === "downloading" && Number(updateUi.info.retry_attempt) > 0
        && Number(ev.downloaded_bytes) > Number(updateUi.info.downloaded_bytes || 0)) {
        patch.retry_attempt = 0;
        patch.retry_max = 0;
      }
      if (Number(updateUi.info.retry_attempt) > 0 && "retry_attempt" in patch && Number(patch.retry_attempt) === 0) {
        updateUi.recoveredAt = Date.now();
        setTimeout(() => renderUpdateModal(), RECOVERED_NOTICE_MS + 50);
      }
      if (cur !== "downloading") { patch.phase = "downloading"; patch.downloading = true; }
      mergeUpdateInfo(patch);
    }
    return;
  }
  mergeUpdateInfo(ev);
  if (ev.type === "update_status" && ev.phase === "cancelled") {
    showToast(t("upd.cancelledToast"), "info");
    return;
  }
  if (ev.manual && ev.type === "update_status" && !ev.checking) {
    if (ev.update_available && ev.latest_version
      && (ev.phase === "idle" || ev.phase === "error" || ev.phase === "verification_failed")) {
      openUpdateModal(null, { manual: true });
      return;
    }
    if (ev.phase !== "ready_to_install" && ev.phase !== "installing" && ev.phase !== "stopping_processing"
      && ev.phase !== "verification_failed") {
      showToast(ev.update_available ? t("upd.checkToastAvail", { ver: ev.latest_version })
        : (ev.error ? (ev.message || t("upd.errCheck")) : t("upd.checkToastLatest")), "info");
    }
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
    if (res && res.update_available && res.latest_version) {
      const tag = currentTag(res);
      autoPromptedTag = tag;
      openUpdateModal(null, { manual: true });
    }
  } catch (_e) {
    updateUi.info.checking = false;
    updateUi.info.phase = "error";
    updateUi.info.error = t("upd.errCheck");
    updateUi.info.message = t("upd.checkFailMsg");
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
  const phase = updatePhase(i);
  const isInstall = phase === "ready" && Boolean(i.ready_to_install);
  if (phase === "error") {
    updateUi.info.error = "";
    updateUi.info.message = "";
  }
  try {
    let res = null;
    if (isInstall && api() && api().install_update_and_restart) {
      res = await api().install_update_and_restart();
    } else if (api() && api().start_update_download) {
      res = await api().start_update_download();
    } else if (api() && api().download_and_install_update) {
      res = await api().download_and_install_update();
    }
    if (res && !res.ok && res.message) {
      updateUi.info.phase = "error";
      updateUi.info.error = res.message;
      updateUi.info.message = res.message;
      updateUi.info.downloading = false;
      updateUi.info.installing = false;
      mergeUpdateInfo(updateUi.info);
      showToast(res.message, "warn");
      return;
    }
    if (res && res.ok) {
      if (isInstall) {
        updateUi.info.phase = res.phase || (res.stopping_processing ? "stopping_processing" : "installing");
        updateUi.info.downloading = false;
        updateUi.info.installing = true;
      } else if (res.ready_to_install && !res.started) {
        updateUi.info.phase = "ready_to_install";
        updateUi.info.ready_to_install = true;
        updateUi.info.downloading = false;
        updateUi.info.installing = false;
      } else {
        updateUi.info.phase = "downloading";
        updateUi.info.downloading = true;
        updateUi.info.installing = false;
        updateUi.info.ready_to_install = false;
      }
      updateUi.info.error = "";
      updateUi.info.message = "";
      mergeUpdateInfo(updateUi.info);
    }
  } catch (_e) {
    updateUi.info.phase = "error";
    updateUi.info.error = t("upd.startFail");
    updateUi.info.message = t("upd.startFailMsg");
    updateUi.info.downloading = false;
    updateUi.info.installing = false;
    mergeUpdateInfo(updateUi.info);
    showToast(updateUi.info.message, "warn");
  }
}

// Кнопка «Обновить» в «Настройки → Расширенные».
// Доступное и ещё не скачанное обновление стартует загрузку сразу (без промежуточной
// модалки с повторной кнопкой), но окно прогресса открывается единое.
export async function handleSettingsUpdateAction(trigger = null) {
  const i = updateUi.info;
  const phase = updatePhase(i);
  const frozen = Boolean(i.is_frozen !== undefined ? i.is_frozen : updateUi.frozen);
  const hasAsset = Boolean(i.asset && i.asset.browser_download_url);
  if (!frozen || !hasAsset) {
    if (api()) api().open_release_page(i.release_url || "");
    return;
  }
  // Готово к установке — открываем модалку подтверждения установки.
  if (phase === "ready" || Boolean(i.ready_to_install)) {
    openUpdateModal(trigger, { manual: true });
    return;
  }
  // Уже идёт скачивание/проверка/установка/проверка обновлений — показываем статус.
  if (updateBusy(i) || phase === "downloading" || phase === "preparing"
    || phase === "stopping" || phase === "installing" || phase === "cancelling"
    || phase === "checking") {
    openUpdateModal(trigger, { manual: true });
    return;
  }
  // idle/проверено/error: закрываем настройки и сразу запускаем скачивание.
  closeSettingsBeforeUpdate();
  await handleUpdatePrimaryAction();
  openUpdateModal(trigger, { manual: true });
}

// «Что нового» — один раз после первого запуска новой версии (заметки из CHANGELOG.md, без сети).
async function maybeShowWhatsNew() {
  const modal = $("modal-whats-new");
  if (!modal || !api() || !api().get_whats_new) return;
  try {
    const res = await api().get_whats_new();
    if (!res || !res.show || !res.notes) return;
    const upd = $("modal-update");
    if (upd && !upd.classList.contains("hidden")) return;
    const parsed = parseReleaseNotes(res.notes);
    const box = $("whats-new-notes");
    if (!box || !parsed.blocks.length) { api().ack_whats_new?.(); return; }
    box.textContent = "";
    renderNoteBlocks(box, parsed.blocks);
    const title = $("whats-new-title");
    if (title) title.textContent = t("wn.titleVer", { ver: res.version });
    const sub = $("whats-new-sub");
    if (sub) sub.textContent = res.from_version ? t("wn.fromVer", { ver: res.from_version }) : "";
    updateUi.whatsNewMeta = { version: res.version, from_version: res.from_version || "" };
    modal.classList.remove("hidden");
    const ok = $("btn-whats-new-close");
    if (ok) setTimeout(() => ok.focus(), 30);
  } catch (_e) { /* заметки — не критичны */ }
}

function closeWhatsNew() {
  const modal = $("modal-whats-new");
  if (modal) modal.classList.add("hidden");
  try { api()?.ack_whats_new?.(); } catch (_e) { /* ignore */ }
}

export function initUpdateUi() {
  const badge = $("btn-update-badge");
  const settingsAction = $("btn-settings-update-action");
  if (badge) badge.addEventListener("click", () => openUpdateModal(badge));
  if (settingsAction) settingsAction.addEventListener("click", () => {
    handleSettingsUpdateAction(settingsAction);
  });

  const closeBtn = $("btn-close-update");
  if (closeBtn) closeBtn.addEventListener("click", () => closeUpdateModal(false));
  const laterBtn = $("btn-update-later");
  if (laterBtn) laterBtn.addEventListener("click", () => {
    const phase = updatePhase(updateUi.info);
    if (phase === "idle" && updateUi.info.update_available) {
      dismissedUpdateTag = currentTag();
      autoPromptedTag = dismissedUpdateTag;
    }
    if (phase === "ready") readyPromptedTag = currentTag();
    closeUpdateModal(false);
  });
  const cancelBtn = $("btn-update-cancel-download");
  if (cancelBtn) cancelBtn.addEventListener("click", async () => {
    if (api() && api().cancel_update_download) {
      await api().cancel_update_download();
    }
  });
  const primary = $("btn-update-primary");
  if (primary) primary.addEventListener("click", handleUpdatePrimaryAction);
  const onExitBtn = $("btn-update-on-exit");
  if (onExitBtn) onExitBtn.addEventListener("click", async () => {
    if (!api() || !api().set_install_on_exit) return;
    const want = !updateUi.info.install_on_exit;
    try {
      const res = await api().set_install_on_exit(want);
      if (res && res.ok === false) showToast(res.message || t("upd.onExitFail"), "warn");
      else if (res) mergeUpdateInfo({ install_on_exit: Boolean(res.install_on_exit) });
    } catch (_e) {
      showToast(t("upd.onExitFail"), "warn");
    }
  });

  // Сторож: если долго нет событий в «занятой» фазе, перечитываем состояние с сервера.
  setInterval(async () => {
    const i = updateUi.info;
    const phase = updatePhase(i);
    const watched = phase === "downloading" || phase === "preparing" || phase === "stopping" || phase === "installing";
    if (!watched || !api() || !api().get_update_state) return;
    if (Date.now() - (updateUi.lastEventAt || 0) < WATCHDOG_STALL_MS) return;
    try {
      mergeUpdateInfo(await api().get_update_state());
    } catch (_e) { /* сервер может быть закрыт на установке */ }
  }, 5000);

  window.addEventListener("focus", () => {
    clearReadyAttention();
    maybeAutoOpenUpdate();
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      clearReadyAttention();
      maybeAutoOpenUpdate();
    }
  });

  const wnClose = $("btn-whats-new-close");
  if (wnClose) wnClose.addEventListener("click", closeWhatsNew);
  const wnModal = $("modal-whats-new");
  if (wnModal) wnModal.addEventListener("click", (e) => { if (e.target === wnModal) closeWhatsNew(); });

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

  const checkBtn = $("btn-check-updates");
  if (checkBtn) checkBtn.addEventListener("click", handleCheckUpdates);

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
  setTimeout(maybeShowWhatsNew, 2500);
}

export function rerenderUpdateIfOpen() {
  renderUpdateBadge();
  renderFloatingUpdateBadge();
  renderSettingsUpdateBlock();
  const modal = $("modal-update");
  if (modal && !modal.classList.contains("hidden")) {
    renderUpdateModal();
  }
  const wn = $("modal-whats-new");
  if (wn && !wn.classList.contains("hidden") && updateUi.whatsNewMeta) {
    const title = $("whats-new-title");
    if (title) title.textContent = t("wn.titleVer", { ver: updateUi.whatsNewMeta.version });
    const sub = $("whats-new-sub");
    if (sub) sub.textContent = updateUi.whatsNewMeta.from_version ? t("wn.fromVer", { ver: updateUi.whatsNewMeta.from_version }) : "";
  }
}
