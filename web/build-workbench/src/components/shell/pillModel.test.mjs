import assert from "node:assert/strict";
import test from "node:test";

test("header pill prioritizes decisions, then readiness, then remaining checks", async () => {
  const { headerPill } = await import("./pillModel.ts");

  assert.deepEqual(headerPill(3, 6, false), {
    label: "decisions",
    count: 3,
    tone: "attention",
    target: "decisions",
  });
  assert.deepEqual(headerPill(3, 0, true), {
    label: "decisions",
    count: 3,
    tone: "attention",
    target: "decisions",
  });
  assert.deepEqual(headerPill(0, 0, true), {
    label: "ready",
    count: 0,
    tone: "ready",
    target: "seal",
  });
  assert.deepEqual(headerPill(0, 6, false), {
    label: "checks",
    count: 6,
    tone: "checks",
    target: "seal",
  });
});
