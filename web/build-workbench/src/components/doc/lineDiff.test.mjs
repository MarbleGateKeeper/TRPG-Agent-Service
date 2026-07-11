import assert from "node:assert/strict";
import test from "node:test";

test("line diff marks identical lines as unchanged", async () => {
  const { lineDiff } = await import("./lineDiff.ts");

  assert.deepEqual(lineDiff("alpha\nbeta", "alpha\nbeta"), [
    { kind: "same", text: "alpha" },
    { kind: "same", text: "beta" },
  ]);
});

test("line diff emits removals before additions for replacements", async () => {
  const { lineDiff } = await import("./lineDiff.ts");

  assert.deepEqual(lineDiff("alpha", "beta"), [
    { kind: "removed", text: "alpha" },
    { kind: "added", text: "beta" },
  ]);
});

test("line diff preserves surrounding lines across insertions and deletions", async () => {
  const { lineDiff } = await import("./lineDiff.ts");

  assert.deepEqual(lineDiff("alpha\ngamma", "alpha\nbeta\ngamma"), [
    { kind: "same", text: "alpha" },
    { kind: "added", text: "beta" },
    { kind: "same", text: "gamma" },
  ]);
  assert.deepEqual(lineDiff("alpha\nbeta\ngamma", "alpha\ngamma"), [
    { kind: "same", text: "alpha" },
    { kind: "removed", text: "beta" },
    { kind: "same", text: "gamma" },
  ]);
});

test("line diff handles empty text boundaries", async () => {
  const { lineDiff } = await import("./lineDiff.ts");

  assert.deepEqual(lineDiff("", ""), [{ kind: "same", text: "" }]);
  assert.deepEqual(lineDiff("", "alpha"), [
    { kind: "removed", text: "" },
    { kind: "added", text: "alpha" },
  ]);
});

test("line diff falls back to removed/added blocks beyond the size cap", async () => {
  const { lineDiff } = await import("./lineDiff.ts");

  const before = Array.from({ length: 2100 }, (_, index) => `a${index}`).join("\n");
  const after = Array.from({ length: 2100 }, (_, index) => `b${index}`).join("\n");
  const lines = lineDiff(before, after);

  assert.equal(lines.length, 4200);
  assert.ok(lines.slice(0, 2100).every((line) => line.kind === "removed"));
  assert.ok(lines.slice(2100).every((line) => line.kind === "added"));
});
