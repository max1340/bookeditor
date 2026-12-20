import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

// Exercise the actual handlers without starting WebView or touching user settings.
function handler(file, name, env) {
  const src = readFileSync(new URL(`../frontend/js/${file}.js`, import.meta.url), "utf8");
  const start = src.search(new RegExp(`^(?:export )?(?:async )?function ${name}\\(`, "m"));
  assert.ok(start >= 0, name);
  const body = src.slice(start, src.indexOf("\n}", start) + 2).replace(/^export /, "");
  return Function(...Object.keys(env), "return " + body)(...Object.values(env));
}

test("restart targets only the card through preflight and never leaks into the next run", async () => {
  const state = { queue: [{id:"A"}, {id:"B"}], checkedQueueIds: new Set(["B"]), settings: {} };
  const env = { state, t:String, $: () => ({classList:{remove(){}}}), sanitizeBatchSize:Number,
    sanitizeBatchCharBudget:Number, sanitizeAiConcurrency:Number, sanitizeParallelBooks:Number,
    api: () => ({preflight_check: async () => ({ok:true,ready:false})}) };
  env.currentRunOptions = handler("settings", "currentRunOptions", env);
  await handler("settings", "handleRunClick", env)({targetId:"A", action:"restart"});
  assert.deepEqual(state.preflightOptions.item_ids, ["A"]);
  assert.equal(state.preflightOptions.checkpoint_action, "restart");
  assert.deepEqual(env.currentRunOptions().item_ids, ["B"]);
  assert.equal(env.currentRunOptions().checkpoint_action, "resume");
});

test("cancel drops both output settings without persistence", () => {
  const state = {settings:{save_mode:"library",output_format:"fb2"},saveMode:"library",outputDraft:{output_format:"epub"}};
  const env = {state, $: id => id === "modal-settings" ? {classList:{add(){}}} : null,
    toggleSettingsModelDropdown(){}, resetSettingsConnection(){}, renderFormatControls(){}};
  env.setSaveMode = handler("main","setSaveMode",env);
  env.setSaveMode("overwrite",true);
  assert.equal(state.saveMode,"library");
  assert.equal(state.outputDraft.save_mode,"overwrite");
  handler("settings","closeSettingsModal",env)();
  assert.equal(state.outputDraft,null);
  assert.equal(state.saveMode,"library");
  assert.equal(state.settings.output_format,"fb2");
});

test("late XML response cannot replace another book", async () => {
  const state = {activeId:"A",xmlUserEdited:true};
  let resolve;
  const flush = handler("main","flushXmlBeforeSave",{state, $:()=>({value:"edit"}),
    api:()=>({live_edit_xml:()=>new Promise(r=>{resolve=r;})}), applyPreviewPayload:assert.fail});
  const pending = flush();
  state.activeId = "B";
  resolve({ok:true,id:"A"});
  assert.equal(await pending,false);
});

test("navigation waits for the newest XML while a previous request is pending", async () => {
  const state = {activeId:"A",xmlUserEdited:true}, editor={value:"first"}, sent=[], previews=[];
  const flush = handler("main","flushXmlBeforeSave",{state, $:()=>editor,
    api:()=>({live_edit_xml:async (id,xml)=>{sent.push(xml);return {ok:true,id,xml};}}),
    applyPreviewPayload:r=>previews.push(r.xml)});
  const pending = flush("A",true);
  editor.value = "second";
  assert.equal(await flush(),true);
  await pending;
  assert.deepEqual(sent,["first","second"]);
  assert.deepEqual(previews,["second"]);
});

test("save count and request use only ready queue IDs", () => {
  const state = {queue:[
    {id:"draft",status:"done",finalized:false},
    {id:"saved",status:"done",finalized:true},
    {id:"changed",status:"done",finalized:true,unsaved:true},
    {id:"busy",status:"done",in_current_run:true},
    {id:"review",status:"done",pending_review_count:1},
    {id:"stopped",status:"stopped"}
  ],library:[{id:"outside",status:"done"}]};
  assert.deepEqual(handler("main","readyToSaveIds",{state})(),["draft","changed"]);
});
