import assert from "node:assert/strict";
import test from "node:test";
import { apiErrorMessage } from "./copy.ts";

test("apiErrorMessage maps turn_in_progress to a waiting hint", () => {
  const message = apiErrorMessage("409 turn_in_progress");
  assert.ok(message.includes("正在处理"), message);
  assert.ok(!message.includes("维护者"), message);
});

test("apiErrorMessage keeps generic fallback for unknown errors", () => {
  const message = apiErrorMessage("500 boom");
  assert.ok(message.includes("维护者"), message);
});
