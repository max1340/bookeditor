import assert from "node:assert/strict";
import { pickProviderTag, ensureProviderSelection } from "../frontend/js/provider_utils.js";

const endpoints = [
  { tag: "sail-research", provider_name: "Sail Research" },
  { tag: "inferact-vllm", provider_name: "Inferact vLLM" },
];

assert.deepEqual(pickProviderTag(endpoints, "sail-research"), {
  tag: "sail-research",
  name: "Sail Research",
  reset: false,
});
assert.deepEqual(pickProviderTag(endpoints, "SAIL-RESEARCH"), {
  tag: "sail-research",
  name: "Sail Research",
  reset: false,
});
assert.deepEqual(pickProviderTag(endpoints, "old-provider"), {
  tag: "",
  name: "",
  reset: true,
});
assert.deepEqual(pickProviderTag(endpoints, ""), {
  tag: "",
  name: "",
  reset: false,
});
assert.deepEqual(pickProviderTag([], "sail-research"), {
  tag: "",
  name: "",
  reset: true,
});
assert.equal(ensureProviderSelection(endpoints, "missing").tag, "");
assert.equal(ensureProviderSelection(endpoints, "inferact-vllm").name, "Inferact vLLM");

console.log("v24_frontend: ok");
