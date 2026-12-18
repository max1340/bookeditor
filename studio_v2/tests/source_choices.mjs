import assert from "node:assert/strict";
import { withSourceChoices } from "../frontend/js/sourcechoices.js";
const groups = [{ id: "a" }, { id: "b" }];
let requests = 0;
const send = async choices => {
  requests++;
  if (!choices.b) return { reason: "source_choices", groups };
  assert.deepEqual(choices, { a: "separate", b: "item-2" });
  return { ok: true };
};
assert.deepEqual(await withSourceChoices(send, async group => group.id === "a" ? "group" : null),
  { ok: false, cancelled: true });
assert.equal(requests, 1);
assert.deepEqual(await withSourceChoices(send, async group => group.id === "a" ? "separate" : "item-2"), { ok: true });
assert.equal(requests, 3);
