import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../frontend/js/settings.js", import.meta.url), "utf8");
function block(start, end) {
  const first = source.indexOf(start);
  const last = source.indexOf(end, first + start.length);
  assert.ok(first >= 0 && last > first);
  return source.slice(first, last).replaceAll("export ", "");
}

const elements = new Map();
function $(id) {
  if (!elements.has(id)) {
    const classes = new Set();
    elements.set(id, { value: "", classList: {
      add: value => classes.add(value),
      remove: value => classes.delete(value),
      contains: value => classes.has(value),
      toggle: (value, on) => on ? classes.add(value) : classes.delete(value),
    } });
  }
  return elements.get(id);
}

const calls = [];
const state = {
  editingProvider: "local", draftProviders: {},
  settings: { active_provider: "local", auto_connect: true, use_ai: true },
};
const draft = { base_url: "http://127.0.0.1:11434/v1", api_key: "", model: "" };
const api = () => ({
  test_connection: (...args) => new Promise((resolve, reject) => calls.push({ args, resolve, reject })),
});
const context = runInNewContext([
  "let pendingConnection = null; let settingsConnectionResult = null;",
  block("export function renderModalConnStatus", "export function setGuideTab"),
  block("function renderSettingsConnection", "export async function saveSettingsFromModal"),
  "({openSettingsModal, closeSettingsModal, resetSettingsConnection, testSettingsConnection, autoConnectOnStartup})",
].join("\n"), {
  $, api, state, t: key => key,
  defaultFormat: () => "fb2", renderFormatControls() {}, setSaveMode() {},
  getEditingProviderDraft: pid => state.draftProviders[pid] || draft,
  getProviderSlot: () => draft,
  getProviderDef: pid => ({ requires_key: pid === "openrouter" }),
  flushCurrentProviderDraft() {}, renderSettingsModelOptions() {}, renderOpenRouterProviderBlock() {},
  toggleModelSwitcher() {}, toggleSettingsModelDropdown() {}, populateSettingsModal() {},
  setSettingsTab() {}, syncSettingsNavIndicator() {}, refreshSettingsDictionary() {},
  renderHeaderAiStatus() {}, renderModelSwitcher() {},
});
const { openSettingsModal, closeSettingsModal, resetSettingsConnection, testSettingsConnection, autoConnectOnStartup } = context;
const reason = $("settings-conn-reason");
const test = $("btn-test-conn");
const refresh = $("btn-refresh-models");
const modal = $("modal-settings");
const failure = { ok: false, kind: "connection", message: "Start the local server." };

modal.classList.add("hidden");
await autoConnectOnStartup();
openSettingsModal();
openSettingsModal();
assert.equal(calls.length, 0);
const selectProvider = block("export function selectSettingsProvider", "export function syncUiLangControl");
assert.doesNotMatch(selectProvider, /testSettingsConnection\(|syncOpenRouterProviderUi\(/);

let pending = testSettingsConnection();
await testSettingsConnection();
assert.equal(calls.length, 1);
assert.deepEqual(calls[0].args, [draft.base_url, "", 120, "local", true]);
assert.ok(test.disabled && refresh.disabled && refresh.classList.contains("is-spin"));
calls[0].resolve(failure);
await pending;
assert.equal(reason.textContent, failure.message);
assert.ok(!test.disabled && !refresh.disabled && !refresh.classList.contains("is-spin"));
assert.equal(state.connection, undefined);

pending = testSettingsConnection();
resetSettingsConnection();
calls[1].resolve({ ok: true, models: ["outdated"], selected_model: "outdated" });
await pending;
assert.equal(reason.textContent, "");
assert.deepEqual(state.draftProviders, {});

pending = testSettingsConnection();
closeSettingsModal();
openSettingsModal();
calls[2].resolve(failure);
await pending;
assert.equal(reason.textContent, "");

pending = testSettingsConnection();
calls[3].reject(new Error("Mock transport error"));
await pending;
assert.equal(reason.textContent, "set.connFailed");
assert.ok(!test.disabled && !refresh.disabled && !refresh.classList.contains("is-spin"));

pending = testSettingsConnection();
calls[4].resolve({ ok: true, connected: true, models: ["mock"], models_meta: [{ id: "mock" }], selected_model: "mock" });
await pending;
assert.equal(state.draftProviders.local.model, "mock");
assert.equal(state.connection, undefined);

closeSettingsModal();
draft.model = "saved-model";
pending = autoConnectOnStartup();
assert.deepEqual(calls[5].args, ["", "", 6, "local"]);
openSettingsModal();
await testSettingsConnection();
assert.equal(calls.length, 6);
calls[5].resolve(failure);
await pending;
assert.equal(reason.textContent, "");
assert.ok(!test.disabled && !refresh.disabled);
console.log("Settings connection scenarios passed");
