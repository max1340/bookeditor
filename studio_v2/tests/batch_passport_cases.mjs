import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const elements = new Map();
function $(id) {
  if (!elements.has(id)) {
    const classes = new Set(id === "modal-batchpass" ? ["hidden"] : []);
    elements.set(id, {
      innerHTML: "",
      addEventListener() {},
      classList: {
        add: name => classes.add(name),
        remove: name => classes.delete(name),
        contains: name => classes.has(name),
        toggle: (name, on) => on ? classes.add(name) : classes.delete(name),
      },
    });
  }
  return elements.get(id);
}

const requests = [];
const flush = () => new Promise(resolve => setImmediate(resolve));
const api = () => ({ get_queue_metadata_audit: () => new Promise(resolve => requests.push(resolve)) });
const source = readFileSync(new URL("../frontend/js/batchpassport.js", import.meta.url), "utf8");
const ui = runInNewContext(
  source.replace(/^import .*$/gm, "").replaceAll("export ", "") +
    "\n({view, openBatchPassport, openBatchPassportConfirm, handleQueueAuditEvent, chooseRow, " +
    "finishEditing, collectPayload})",
  { $, api, t: key => key, icon: () => "", escapeHtml: value => String(value ?? ""), state: {} },
);
const { view } = ui;
const old = {
  item_id: "a", revision: 0, origin: "local",
  current: { title: "Title 1", author: "Book Author", series: "Cycle", series_no: 3 },
  proposed: { title: "Title", author: "Book Author" },
};
const snapshot = (snapshot_id, suggestions) => ({ ok: true, snapshot_id, suggestions, count: suggestions.length });
const payload = () => JSON.parse(JSON.stringify(ui.collectPayload()));
const open = ui.openBatchPassport();
requests.shift()(snapshot(1, [old]));
await open;
assert.deepEqual(payload(), [{ item_id: "a", revision: 0, title: "Title" }]);

ui.chooseRow(view.rows[0], false);
view.editingId = "a";
const body = $("batchpass-body");
body.innerHTML = "active editor";
ui.handleQueueAuditEvent({ snapshot_id: 2 });
requests.shift()(snapshot(3, [{ ...old, proposed: { title: "New suggestion" } }]));
await flush();
assert.equal(body.innerHTML, "active editor");
ui.finishEditing();
assert.deepEqual(payload(), []);
assert.match(body.innerHTML, /New suggestion/);

ui.chooseRow(view.rows[0], true);
ui.handleQueueAuditEvent({ snapshot_id: 4 });
ui.handleQueueAuditEvent({ snapshot_id: 5 });
const [older, newer] = requests.splice(0);
newer(snapshot(7, [{ ...old, proposed: { title: "Latest suggestion" } }]));
older(snapshot(6, []));
await flush();
assert.deepEqual(payload(), [{ item_id: "a", revision: 0, title: "New suggestion" }]);

ui.handleQueueAuditEvent({ snapshot_id: 8 });
ui.openBatchPassportConfirm([{ ...old, proposed: { title: "Title", series: "", series_no: null } }]);
requests.shift()(snapshot(9, []));
await flush();
assert.deepEqual(payload(), [{ item_id: "a", title: "Title", series: "", series_no: null }]);
