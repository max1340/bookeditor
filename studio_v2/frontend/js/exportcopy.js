/* Отдельная копия готового файла. Не меняет формат книги и состояние редактора. */
import { $, state } from "./state.js";
import { api } from "./api.js";
import { availableFormats } from "./formats.js";
import { t } from "./i18n.js";

export function copyFormats(entry) {
  if (entry.status !== "done" || !entry.saved_current || !entry.output_exists || !entry.output_path
      || entry.is_draft || entry.unsaved || entry.is_processing || entry.has_checkpoint) return [];
  const src = entry.out_format;
  if (entry.pipeline_mode === "native_epub" && src !== "epub") return [];
  return availableFormats().filter(({ id }) =>
    (src === "epub" && id === "fb2") || (src === "fb2" && id !== "fb2"));
}

export function openCopyExport(entry, format, anchor, toast, refreshAfterAdd = null) {
  const modal = $("modal-export-copy");
  const form = modal.querySelector("form");
  const path = $("export-copy-path");
  const pick = $("export-copy-pick");
  const cancel = $("export-copy-cancel");
  const save = $("export-copy-save");
  const error = $("export-copy-error");
  let busy = false;
  const suggested = entry.output_path.replace(/\.[^./\\]+$/, format.ext);
  const managed = Boolean(refreshAfterAdd);
  const firstControl = managed ? cancel : path;
  const saveLabel = t(managed ? "lib.addFormatSave" : "lib.copySave");
  $("export-copy-title").textContent = t(managed ? "lib.addFormatTitle" : "lib.copyTitle", { fmt: format.label });
  $("export-copy-hint").textContent = t(managed ? "lib.addFormatHint" : "lib.copyHint");
  $("export-copy-destination").classList.toggle("hidden", managed);
  save.textContent = saveLabel;
  path.value = suggested;
  pick.classList.toggle("hidden", !state.canPickExportFolder);
  error.textContent = "";
  modal.classList.remove("hidden");

  function focusName() {
    if (managed) { cancel.focus(); return; }
    path.focus();
    const start = Math.max(path.value.lastIndexOf("/"), path.value.lastIndexOf("\\")) + 1;
    const dot = path.value.lastIndexOf(".");
    path.setSelectionRange(start, dot > start ? dot : path.value.length);
  }
  function close() {
    if (busy) return;
    modal.classList.add("hidden");
    form.onsubmit = modal.onkeydown = modal.onclick = cancel.onclick = pick.onclick = null;
    anchor?.focus({ preventScroll: true });
  }
  function setBusy(value) {
    busy = value;
    for (const control of form.elements) control.disabled = value;
  }

  cancel.onclick = close;
  modal.onclick = (e) => { if (e.target === modal) close(); };
  modal.onkeydown = (e) => {
    e.stopPropagation();
    if (e.key === "Escape") {
      e.preventDefault();
      close();
    } else if (e.key === "Tab" && !busy) {
      if (e.shiftKey && e.target === firstControl) { e.preventDefault(); save.focus(); }
      if (!e.shiftKey && e.target === save) { e.preventDefault(); firstControl.focus(); }
    }
  };
  pick.onclick = async () => {
    setBusy(true);
    try {
      const res = await api().pick_export_folder();
      if (res?.folder) {
        const name = path.value.split(/[\\/]/).pop() || suggested.split(/[\\/]/).pop();
        path.value = res.folder.replace(/[\\/]$/, "") + (res.folder.includes("\\") ? "\\" : "/") + name;
        error.textContent = "";
      } else if (res?.message) error.textContent = res.message;
    } finally {
      setBusy(false);
      focusName();
    }
  };
  form.onsubmit = async (e) => {
    e.preventDefault();
    if (busy || !path.value.trim()) return;
    setBusy(true);
    save.textContent = t("lib.converting", { fmt: format.label });
    error.textContent = "";
    let res;
    try {
      res = managed ? await api().add_library_format(entry.id, format.id)
        : await api().export_library_copy(entry.id, format.id, path.value.trim());
    } catch {
      res = { ok: false };
    } finally {
      setBusy(false);
      save.textContent = saveLabel;
    }
    if (!res?.ok) {
      error.textContent = res?.message || t("lib.convertFailed");
      focusName();
      return;
    }
    close();
    if (managed) await refreshAfterAdd();
    const warning = Boolean(res.warnings?.length);
    toast(t(warning ? "lib.copyWarning" : "lib.copyDone", { path: res.path }), warning ? "warn" : "ok");
  };
  focusName();
}
