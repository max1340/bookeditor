import assert from "node:assert/strict";

const elements = new Map();
function element(id) {
  if (!elements.has(id)) {
    const classes = new Set();
    elements.set(id, {
      style: {}, handlers: {}, elements: [], classList: {
        add: (k) => classes.add(k), remove: (k) => classes.delete(k),
        toggle: (k, on) => on ? classes.add(k) : classes.delete(k), contains: (k) => classes.has(k),
      },
      addEventListener(k, f) { this.handlers[k] = f; },
      getBoundingClientRect: () => ({ width: 240, height: 300, left: 40, top: 40, right: 60, bottom: 60 }),
      querySelector: (s) => s === "form" ? element("form") : null,
      focus() {}, setSelectionRange() {}, setAttribute() {}, remove() {},
    });
  }
  return elements.get(id);
}
let menu;
globalThis.window = { location: { protocol: "file:" }, innerWidth: 1300, innerHeight: 850, addEventListener() {} };
globalThis.document = {
  readyState: "loading", addEventListener() {}, getElementById: element,
  createElement: () => element(Symbol()), body: { appendChild(el) { menu = el; } },
};
globalThis.requestAnimationFrame = (fn) => fn();

const { openLibraryMenu, renderLibraryCardHtml } = await import("../frontend/js/main.js");
const { state } = await import("../frontend/js/state.js");
const { copyFormats } = await import("../frontend/js/exportcopy.js");
const { openCopyExport } = await import("../frontend/js/exportcopy.js");
const { setLang } = await import("../frontend/js/i18n.js");
const calls = [];
window.pywebview = { api: {
  async export_library_copy(...args) { calls.push(args); return { ok: false, message: "exists" }; },
  async pick_export_folder() { return { folder: "D:\\Copies" }; },
} };
const entry = { id: "test", title: "Test", status: "done", pipeline_mode: "native_epub", out_format: "epub",
  saved_current: true, output_exists: true, output_path: "D:\\Books\\Test.epub" };
state.outputFormats = ["fb2", "epub"].map(id => ({ id, label: id.toUpperCase(), ext: "." + id }));
state.library = [entry];
state.canPickExportFolder = true;
for (const field of ["is_processing", "unsaved", "is_draft", "has_checkpoint"]) {
  assert.deepEqual(copyFormats({ ...entry, [field]: true }), []);
}
assert.deepEqual(copyFormats({ ...entry, output_exists: false }), []);
assert.deepEqual(copyFormats({ ...entry, out_format: "fb2", pipeline_mode: "fb2_pipeline" }).map(f => f.id), ["epub"]);
for (const [view, lang, text] of [["grid", "ru", "Экспортировать копию в FB2…"], ["list", "en", "Export a copy as FB2…"]]) {
  setLang(lang);
  assert.match(renderLibraryCardHtml(entry, { view }), /data-lib-action="menu"/);
  openLibraryMenu(entry.id, element("anchor"));
  assert.ok(menu.innerHTML.includes(text));
  assert.doesNotMatch(menu.innerHTML, /data-menu-action="convert"/);
  const action = menu.innerHTML.match(/data-menu-action="(export-copy-[^"]+)"/)[1];
  await menu.handlers.click({ target: { closest: () => ({ dataset: { menuAction: action } }) } });
  const path = element("export-copy-path");
  assert.equal(path.value, "D:\\Books\\Test.fb2");
  await element("export-copy-pick").onclick();
  assert.equal(path.value, "D:\\Copies\\Test.fb2");
  if (view === "list") {
    await element("form").onsubmit({ preventDefault() {} });
    assert.equal(element("export-copy-error").textContent, "exists");
  }
  element("export-copy-cancel").onclick();
  assert.ok(element("modal-export-copy").classList.contains("hidden"));
  assert.equal(calls.length, view === "grid" ? 0 : 1);
}
assert.deepEqual(calls, [["test", "fb2", "D:\\Copies\\Test.fb2"]]);

const additions = [];
window.pywebview.api.add_library_format = async (...args) => {
  additions.push(args);
  return { ok: true, path: "copy.fb2" };
};
let refreshes = 0;
for (const lang of ["ru", "en"]) {
  setLang(lang);
  openLibraryMenu(entry.id, element("anchor"));
  assert.match(menu.innerHTML, /data-menu-action="add-format-fb2"/);
  const choose = () => openCopyExport(entry, state.outputFormats[0], element("anchor"),
    () => {}, async () => { refreshes++; });
  choose();
  assert.equal(element("export-copy-title").textContent,
    lang === "ru" ? "Добавить FB2 в библиотеку" : "Add FB2 to library");
  assert.ok(element("export-copy-destination").classList.contains("hidden"));
  element("export-copy-cancel").onclick();
  assert.equal(additions.length, refreshes);
  choose();
  await element("form").onsubmit({ preventDefault() {} });
}
assert.deepEqual(additions, [["test", "fb2"], ["test", "fb2"]]);
assert.equal(refreshes, 2);
