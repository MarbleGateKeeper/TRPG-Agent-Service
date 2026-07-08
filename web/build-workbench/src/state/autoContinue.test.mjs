import assert from "node:assert/strict";
import test from "node:test";
import { shouldAutoContinue } from "./autoContinue.ts";

test("shouldAutoContinue continues bounded exhausted turns that changed the workspace", () => {
  assert.equal(
    shouldAutoContinue(
      {
        budgetExhausted: true,
        authorOptions: [],
        processing: { workspaceChanged: true },
      },
      0,
      true,
    ),
    true,
  );
});

test("shouldAutoContinue stops when any continuation guard fails", () => {
  const readyTurn = {
    budgetExhausted: true,
    authorOptions: [],
    processing: { workspaceChanged: true },
  };

  assert.equal(shouldAutoContinue({ ...readyTurn, budgetExhausted: false }, 0, true), false);
  assert.equal(shouldAutoContinue({ ...readyTurn, authorOptions: [{ id: "pick", label: "选项" }] }, 0, true), false);
  assert.equal(shouldAutoContinue({ ...readyTurn, processing: { workspaceChanged: false } }, 0, true), false);
  assert.equal(shouldAutoContinue(readyTurn, 3, true), false);
  assert.equal(shouldAutoContinue(readyTurn, 0, false), false);
  assert.equal(shouldAutoContinue(undefined, 0, true), false);
});
