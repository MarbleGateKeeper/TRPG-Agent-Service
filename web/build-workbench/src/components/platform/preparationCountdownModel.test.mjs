import assert from "node:assert/strict";
import test from "node:test";

const model = await import("./preparationCountdownModel.ts").catch(() => ({}));

test("preparation countdown is deterministic at minute boundaries", () => {
  const now = Date.UTC(2000, 0, 1, 0, 0, 0);
  const deadline = new Date(now + (((2 * 24 + 3) * 60 + 4) * 60 * 1000)).toISOString();

  assert.deepEqual(model.preparationCountdown(deadline, now), {
    expired: false,
    days: 2,
    hours: 3,
    minutes: 4,
  });
});

test("preparation countdown clamps elapsed and invalid deadlines", () => {
  const now = Date.UTC(2000, 0, 2, 0, 0, 0);

  assert.deepEqual(model.preparationCountdown("2000-01-01T00:00:00.000Z", now), {
    expired: true,
    days: 0,
    hours: 0,
    minutes: 0,
  });
  assert.equal(model.preparationCountdown("not-a-deadline", now), null);
});
