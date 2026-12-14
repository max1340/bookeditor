import assert from "node:assert/strict";
import { pickProviderTag, ensureProviderSelection } from "../frontend/js/provider_utils.js";
import { formatRateNumber } from "../frontend/js/utils.js";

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

assert.equal(formatRateNumber(0.1), "0.10");
assert.equal(formatRateNumber(0.5), "0.50");
assert.equal(formatRateNumber(0.026), "0.026");
assert.equal(formatRateNumber(0.26), "0.26");

console.log("v24_frontend: ok");
