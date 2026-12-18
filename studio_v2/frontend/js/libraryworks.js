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

// Форматы книги — чипы. У издания из нескольких файлов чипы сами переключают файл, с которым работают
// кнопки карточки («Открыть», меню); полный путь файла лежит в подсказке чипа.
export function workFilesHtml(entry) {
  const variants = entry.variants || [entry];
  const labels = variants.map(entryFormatLabel);
  if (variants.length === 1) {
    return labels[0] ? `<span class="lib-fmt-chip" title="${escapeHtml(fileDescription(entry))}">${escapeHtml(labels[0])}</span>` : "";
  }
  if (
    variants.length > 3
  ) {
    const index = Math.max(0, variants.findIndex((e) => e.id === entry.id));
    const text = `${labels[index] || "?"} ${index + 1}/${variants.length}`;
    const next = variants[(index + 1) % variants.length];
    const title = variants.map((e) => fileDescription(e)).join("\n");
    return `<button type="button" class="lib-fmt-chip is-pick is-active is-cycle" data-lib-pick="${escapeHtml(next.id)}" data-lib-work="${escapeHtml(entry.workKey)}" aria-pressed="true" aria-label="${escapeHtml(workLabels().file)}: ${escapeHtml(text)}" title="${escapeHtml(title)}">${escapeHtml(text)}</button>`;
  }
  const total = new Map();
  for (const label of labels) total.set(label, 1 + (total.get(label) || 0));
  const seen = new Map();
  const chips = variants.map((e, i) => {
    const base = labels[i] || "?";
    const n = 1 + (seen.get(base) || 0);
    seen.set(base, n);
    const text = total.get(base) > 1 ? `${base} ${n}` : base;
    const active = e.id === entry.id;
    return `<button type="button" class="lib-fmt-chip is-pick${active ? " is-active" : ""}" data-lib-pick="${escapeHtml(e.id)}" data-lib-work="${escapeHtml(entry.workKey)}" aria-pressed="${active}" title="${escapeHtml(fileDescription(e))}">${escapeHtml(text)}</button>`;
  }).join("");
  return `<span class="lib-fmt-group" role="group" aria-label="${escapeHtml(workLabels().file)}">${chips}</span>`;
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
