import { api } from "./api.js";
import { getLang, t } from "./i18n.js";

export function bindLibraryTrash(onChange) {
  const dialog = document.getElementById("library-trash");
  const open = document.getElementById("btn-library-trash");
  if (!dialog || !open) return;
  const list = dialog.querySelector(".modal-body");
  const status = dialog.querySelector("[role=status]");
  let busy = false;
  const button = (label, click) => {
    const el = document.createElement("button");
    el.type = "button";
    el.className = "btn btn-secondary btn-sm";
    el.textContent = t(label);
    el.addEventListener("click", click);
    return el;
  };

  function render(items) {
    list.replaceChildren();
    if (!items.length) list.textContent = t("trash.empty");
    for (const item of items) {
      const row = document.createElement("div");
      row.className = "trash-row";
      const info = document.createElement("div");
      const title = document.createElement("strong");
      title.textContent = item.damaged ? t("trash.damaged") : item.title || t("bstat.bookFallback");
      const detail = document.createElement("p");
      detail.className = "modal-sub";
      detail.textContent = [item.author, item.format?.toUpperCase(), item.removed_ms &&
        new Date(item.removed_ms).toLocaleString(getLang(), { dateStyle: "medium", timeStyle: "short" })
      ].filter(Boolean).join(" · ");
      info.append(title, detail);
      row.append(info);
      const restore = button("trash.restore", () => update("restore", item.token));
      restore.disabled = Boolean(item.damaged);
      const discard = button("trash.discard", () => {
        const confirm = button("trash.confirm", () => update("discard", item.token));
        const cancel = button("libDel.cancel", () => {
          row.replaceChildren(info, restore, discard);
          discard.focus();
        });
        row.replaceChildren(info, cancel, confirm);
        cancel.focus();
      });
      row.append(restore, discard);
      list.append(row);
    }
  }

  async function update(action, token) {
    if (busy) return;
    busy = true;
    status.textContent = t("trash.wait");
    list.inert = true;
    try {
      const result = await api().library_trash(action, token);
      if (!result?.ok) {
        status.textContent = result?.message || t("trash.failed");
        return;
      }
      render(result.items);
      if (result.library) onChange(result.library);
      status.textContent = action === "restore" ? t("trash.restored") :
        action === "discard" ? t("trash.discarded") : "";
    } catch {
      status.textContent = t("trash.failed");
    } finally {
      busy = false;
      list.inert = false;
    }
  }

  open.addEventListener("click", () => {
    if (!busy) list.replaceChildren();
    dialog.showModal();
    update("list");
  });
  dialog.querySelector("[data-close]").addEventListener("click", () => dialog.close());
}
