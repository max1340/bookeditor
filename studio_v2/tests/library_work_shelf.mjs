import assert from "node:assert/strict";

const buttons = ["all", "done", "draft", "stopped", "review"].map(libFilter => ({
  dataset: { libFilter }, classList: { toggle() {} }, setAttribute() {},
}));
const grid = { dataset: {}, classList: { toggle() {} } };
const header = {};
const elements = { "lib-grid": grid, "header-lib-count": header, "lib-filters": { querySelectorAll: () => buttons } };
globalThis.window = { location: { protocol: "file:" }, addEventListener() {} };
globalThis.document = {
  readyState: "loading", addEventListener() {}, getElementById: id => elements[id] || null,
};

const { renderLibraryShelf, renderLibraryCardHtml } = await import("../frontend/js/main.js");
const { state } = await import("../frontend/js/state.js");
const { groupLibraryEntries, workCards, confirmWorkLink } = await import("../frontend/js/libraryworks.js");
const { setLang } = await import("../frontend/js/i18n.js");
const common = { title: "Forest", author: "Rowan", status: "done", output_exists: true, work_id: "approved" };
const entries = [
  { ...common, id: "ep1", out_format: "epub", output_path: "A/Forest.epub" },
  { ...common, id: "ep2", out_format: "epub", output_path: "B/Forest.epub", work_candidate_ids: ["other"] },
  { ...common, id: "fb", out_format: "fb2", is_draft: true, output_exists: false, source_path: "C/input" },
  { ...common, id: "other", out_format: "epub", work_id: undefined, work_candidate_ids: ["ep2"] },
];
state.library = entries;
const groups = groupLibraryEntries(entries);
for (const [lang, label, compare] of [["ru", "Файл для действий", "Сопоставить файлы"], ["en", "File for actions", "Compare files"]]) {
  setLang(lang);
  for (const view of ["list", "grid"]) {
    state.libView = view;
    state.libFilter = "all";
    state.libQuery = "";
    renderLibraryShelf();
    assert.equal(header.textContent, "2");
    assert.equal((grid.innerHTML.match(/<article /g) || []).length, 2);
    assert.match(grid.innerHTML, /class="lib-author-count">2</);
    // По одной вкладке на формат: два EPUB сворачиваются в «EPUB 1/2», FB2 отдельно.
    assert.match(grid.innerHTML, />EPUB<span class="lib-fmt-n">1\/2<\/span><\/button><button[^>]*>FB2<\/button>/);
    assert.doesNotMatch(grid.innerHTML, />EPUB 1<\/button>/);
    assert.ok(view !== "list" || grid.innerHTML.includes('class="lib-row-formats"'));
    assert.ok(grid.innerHTML.includes(label) && grid.innerHTML.includes(compare));
    for (const [i, count] of [2, 2, 1, 0, 0].entries()) assert.ok(buttons[i].innerHTML.endsWith(`>${count}</span>`));
    state.libFilter = "draft";
    renderLibraryShelf();
    assert.equal((grid.innerHTML.match(/<article /g) || []).length, 1);
    assert.match(grid.innerHTML, /data-lib-id="fb"/);
    state.libFilter = "all";
    state.libQuery = "b/forest";
    renderLibraryShelf();
    assert.match(grid.innerHTML, /data-lib-id="ep2"/);
    assert.doesNotMatch(grid.innerHTML, /data-lib-id="ep1"/);
    const card = workCards(groups, () => true, new Map([["work:approved", "ep2"]]))[0];
    const html = renderLibraryCardHtml(card, { view });
    assert.match(html, /data-lib-id="ep2"/);
    // Активная вкладка формата переключает на следующий файл того же формата, чужой формат — на его первый файл.
    assert.match(html, /data-lib-pick="ep1"[^>]*aria-pressed="true"/);
    assert.match(html, /data-lib-pick="fb"[^>]*aria-pressed="false"/);
    assert.match(html, /<span class="lib-fmt-n">2\/2<\/span>/);
    for (const path of ["A/Forest.epub", "B/Forest.epub", "C/input"]) assert.ok(html.includes(path));
  }
}

// Свёрнутые полки в режиме плиток: ровная сетка одинаковых ячеек, счётчик сразу за именем.
// Ширина ячейки не зависит от числа книг (скрытая сетка обложек не растягивает группу).
{
  const { readFileSync } = await import("node:fs");
  const css = readFileSync(new URL("../frontend/css/library-settings.css", import.meta.url), "utf8").replace(/\r\n/g, "\n");
  const collapsedShelf = /\.lib-grid\.is-shelf \.lib-author-group\.is-collapsed\s*\{[^}]*\}/;
  assert.ok(collapsedShelf.test(css), "есть правило свёрнутой полки в режиме плиток");
  assert.ok(/\.lib-grid\.is-shelf \.lib-author-group\.is-collapsed\s*\{[^}]*flex:\s*0 0 auto/.test(css), "свёрнутая полка не растягивается по числу книг");
  assert.ok(/\.lib-grid\.is-shelf \.lib-author-group\.is-collapsed\s*\{[^}]*width:\s*180px/.test(css), "ячейки свёрнутых полок одинаковой ширины");
  assert.ok(/\.lib-grid\.is-shelf \.lib-author-group\.is-collapsed \.lib-author-head\s*\{[^}]*justify-content:\s*flex-start/.test(css), "счётчик свёрнутой полки стоит сразу за именем, а не у правого края");
  // Разметка свёрнутой группы несёт is-collapsed, к которому привязано правило.
  state.libView = "grid";
  state.libGrouping = "author";
  state.libFilter = "all";
  state.libQuery = "";
  state.collapsedLibAuthors.add("Rowan");
  renderLibraryShelf();
  assert.match(grid.innerHTML, /lib-author-group is-collapsed/);
  assert.match(grid.innerHTML, /class="lib-author-count">2</);
  state.collapsedLibAuthors.delete("Rowan");
}

let dialog;
document.body = { appendChild(el) { dialog = el; } };
document.createElement = () => {
  const select = { value: "0", addEventListener() {} };
  const details = {};
  return {
    querySelector: s => s === "select" ? select : details, setAttribute() {},
    addEventListener(name, cb) { this[name] = cb; }, showModal() {}, remove() {},
  };
};
const canceled = confirmWorkLink(entries[1], [entries[3]]);
dialog.returnValue = "cancel";
dialog.close();
assert.equal(await canceled, "");
const confirmed = confirmWorkLink(entries[1], [entries[3]]);
dialog.returnValue = "link";
dialog.close();
assert.equal(await confirmed, "other");
