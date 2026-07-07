import assert from "node:assert/strict";
import test from "node:test";
import { journeyFromLedgers } from "./journeyModel.ts";

test("journeyFromLedgers lights canonical milestones and marks the current step", () => {
  const view = journeyFromLedgers({
    confirmationLedger: {
      milestones: {
        "scope-budget": { status: "confirmed" },
        skeleton: { status: "accepted" },
        "regional-flavor": { status: "confirmed" },
      },
    },
  });
  assert.deepEqual(
    view.steps.map((s) => [s.key, s.state]),
    [
      ["scope-budget", "done"],
      ["skeleton", "done"],
      ["timeline", "current"],
      ["beats-details", "todo"],
      ["player-packaging", "todo"],
    ],
  );
  assert.equal(view.extraMilestones, 1);
});

test("journeyFromLedgers handles missing ledgers", () => {
  const view = journeyFromLedgers(undefined);
  assert.equal(view.steps[0].state, "current");
  assert.equal(view.extraMilestones, 0);
});

test("journeyFromLedgers provides compact short labels for narrow layouts", () => {
  const view = journeyFromLedgers(undefined);
  assert.deepEqual(
    view.steps.map((step) => step.shortLabel),
    ["规模", "骨架", "时间线", "节拍", "封装"],
  );
});
