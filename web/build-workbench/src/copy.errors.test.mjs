import assert from "node:assert/strict";
import test from "node:test";
import { apiErrorMessage, blockerLabel } from "./copy.ts";

test("apiErrorMessage maps turn_in_progress to a waiting hint", () => {
  const message = apiErrorMessage("409 turn_in_progress");
  assert.ok(message.includes("正在处理"), message);
  assert.ok(!message.includes("维护者"), message);
});

test("apiErrorMessage keeps generic fallback for unknown errors", () => {
  const message = apiErrorMessage("500 boom");
  assert.ok(message.includes("维护者"), message);
});

test("blockerLabel maps missing_worldgen_protocol to author-facing Chinese", () => {
  assert.equal(
    blockerLabel({ reason: "missing_worldgen_protocol" }),
    "生成引擎五件套还不完整",
  );
});
