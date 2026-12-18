/* Resolve all source choices before sending the run request a second time. */
import { t } from "./i18n.js";

export function askSource(group) {
  const dialog = document.getElementById("source-versions");
  const form = dialog.querySelector("form");
  const select = dialog.querySelector("select");
  dialog.querySelector("h2").textContent = group.title;
  dialog.querySelector("p").textContent = t(group.same_output ? "source.same" : "source.different");
  const list = dialog.querySelector("ul");
  list.replaceChildren();
  select.replaceChildren();
  select.add(new Option(t("source.separate"), "separate"));
  if (group.can_link) select.add(new Option(t("source.group"), "group"));
  const hasActive = group.versions.some(v => v.active);
  if (hasActive && group.same_output) select.add(new Option(t("source.active"), "active"));
  for (const version of group.versions) {
    const label = version.path + " → " + version.output.toUpperCase();
    const row = document.createElement("li");
    row.textContent = label;
    list.appendChild(row);
    if (group.same_output && !hasActive) select.add(new Option(label, version.id));
  }
  return new Promise(resolve => {
    dialog.returnValue = "";
    form.onsubmit = event => {
      event.preventDefault();
      dialog.close(event.submitter?.value === "continue" ? select.value : "");
    };
    dialog.onclose = () => {
      form.onsubmit = dialog.onclose = null;
      resolve(dialog.returnValue || null);
    };
    dialog.showModal();
  });
}

export async function withSourceChoices(send, ask = askSource) {
  const choices = {};
  let result = await send(choices);
  while (result?.reason === "source_choices" && result.groups?.length) {
    for (const group of result.groups) {
      const value = await ask(group);
      if (value === null) return { ok: false, cancelled: true };
      choices[group.id] = value;
    }
    result = await send(choices);
  }
  return result;
}
