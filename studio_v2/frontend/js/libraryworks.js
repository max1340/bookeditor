import { getLang, t } from "./i18n.js";
import { entryFormatLabel } from "./formats.js";
import { escapeHtml } from "./utils.js";

const labels = {
  ru: {
    file: "Файл для действий", compare: "Сопоставить файлы…", title: "Это одно издание?",
    peer: "Сравнить с", group: "Показывать в одной карточке", cancel: "Отмена",
    failed: "Не удалось связать записи",
  },
  en: {
    file: "File for actions", compare: "Compare files…", title: "Are these the same edition?",
    peer: "Compare with", group: "Show on one card", cancel: "Cancel",
    failed: "Could not link entries",
  },
};

export const workLabels = () => labels[getLang()];

export function groupLibraryEntries(entries) {
  const groups = new Map();
  for (const entry of entries) {
    const key = entry.work_id ? "work:" + entry.work_id : "entry:" + entry.id;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(entry);
  }
  return groups;
}

export function workCards(groups, matches, selections) {
  const cards = [];
  for (const [workKey, entries] of groups) {
    const variants = entries.filter(matches);
    if (!variants.length) continue;
    const selected = variants.find(e => e.id === selections.get(workKey)) || variants[0];
    cards.push({ ...selected, variants, workKey });
  }
  return cards;
}

function fileDescription(entry) {
  const path = entry.is_draft ? entry.source_path : entry.output_path || entry.source_path;
  return [entryFormatLabel(entry), entry.is_draft && t("lib.statusDraft"), path || entry.id].filter(Boolean).join(" · ");
}

// Короткое имя файла для выпадающего списка; полный путь остаётся в подсказке.
function fileBaseName(entry) {
  const path = entry.is_draft ? entry.source_path : entry.output_path || entry.source_path;
  return String(path || entry.id || "").split(/[\\/]/).filter(Boolean).pop() || "";
}

function variantOptionLabel(entry) {
  return [entryFormatLabel(entry), entry.is_draft && t("lib.statusDraft"), fileBaseName(entry)].filter(Boolean).join(" · ");
}

export function workFilesHtml(entry) {
  const variants = entry.variants || [entry];
  const counts = new Map();
  for (const e of variants) {
    const label = entryFormatLabel(e);
    if (label) counts.set(label, 1 + (counts.get(label) || 0));
  }
  const chips = Array.from(counts, ([label, n]) =>
    `<span class="lib-fmt-chip">${escapeHtml(label)}${n > 1 ? `<span class="lib-fmt-count">${n}</span>` : ""}</span>`).join("");
  if (variants.length === 1) return chips;
  const options = variants.map(e => `<option value="${escapeHtml(e.id)}"${e.id === entry.id ? " selected" : ""} title="${escapeHtml(fileDescription(e))}">${escapeHtml(variantOptionLabel(e))}</option>`).join("");
  const title = workLabels().file;
  return `${chips}<select class="lib-file-select" data-lib-work="${escapeHtml(entry.workKey)}" aria-label="${title}" title="${escapeHtml(fileDescription(entry))}">${options}</select>`;
}

function editionDetails(entry) {
  return [entry.title, entry.author_display || entry.author, [entry.series, entry.series_no].filter(Boolean).join(" · "),
    fileDescription(entry), entry.source_path !== entry.output_path && !entry.is_draft && entry.source_path].filter(Boolean).join("\n");
}

// Closing the dialog (including Escape) resolves without a selection.
export async function confirmWorkLink(entry, peers, library = []) {
  if (!peers.length) return "";
  const labels = workLabels();
  const groups = groupLibraryEntries(library);
  function detailsForWork(e) {
    const members = groups.get("work:" + e.work_id) || [e];
    return [editionDetails(e), ...members.filter(m => m.id !== e.id).map(fileDescription)].join("\n");
  }
  const dialog = document.createElement("dialog");
  dialog.className = "lib-compare-dialog";
  dialog.setAttribute("aria-labelledby", "lib-compare-title");
  const choices = peers.map((peer, i) =>
    `<option value="${i}">${escapeHtml(fileDescription(peer))}</option>`).join("");
  dialog.innerHTML = `<form method="dialog">
    <h3 id="lib-compare-title">${labels.title}</h3>
    <p class="lib-edition-details">${escapeHtml(detailsForWork(entry))}</p>
    <label>${labels.peer}<select>${choices}</select></label>
    <p class="lib-edition-details" data-peer-details></p>
    <div class="lib-compare-actions"><button class="btn btn-secondary" value="cancel" autofocus>${labels.cancel}</button>
    <button class="btn btn-primary" value="link">${labels.group}</button></div></form>`;
  document.body.appendChild(dialog);
  const select = dialog.querySelector("select");
  const details = dialog.querySelector("[data-peer-details]");
  const update = () => { details.textContent = detailsForWork(peers[Number(select.value)]); };
  select.addEventListener("change", update);
  update();
  return new Promise(resolve => {
    dialog.addEventListener("close", () => {
      const id = dialog.returnValue === "link" ? peers[Number(select.value)].id : "";
      dialog.remove();
      resolve(id);
    }, { once: true });
    dialog.showModal();
  });
}
